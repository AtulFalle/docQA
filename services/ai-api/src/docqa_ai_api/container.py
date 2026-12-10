"""Composition root: the one place that names concrete providers.

Every provider is built by name from ``settings.providers`` through its registry, so swapping an
implementation is a config change. Built-in fakes are always registered; extra provider modules
come from ``settings.plugins``. Construction errors (unknown name, bad parameter, missing plugin)
raise ``ConfigError`` at startup.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from docqa_ai_api.observability import AnswerMetrics, AnswerObserver, build_sink
from docqa_ai_api.services.answering import PROMPT_VERSION, Answerer
from docqa_ai_api.services.cache import AnswerCache, CachedEmbedder, lookups_counter
from docqa_ai_api.services.chunk_store import ChunkStore
from docqa_ai_api.services.indexing import Indexer
from docqa_ai_api.services.retrieval import (
    CandidateSearch,
    HybridSearch,
    Retriever,
    SearchMetrics,
    VectorSearch,
)
from docqa_ai_api.services.rewrite import QuestionRewriter
from docqa_ai_api.services.spelling import QuestionSpeller, SpellingMetrics
from docqa_core.config import ProviderSettings, Settings
from docqa_core.db import make_sessionmaker
from docqa_core.domain.errors import ConfigError
from docqa_core.providers import (
    Chunker,
    Embedder,
    LLMProvider,
    Parser,
    Reranker,
    VectorStore,
    chunkers,
    classifiers,
    embedders,
    llms,
    parsers,
    rerankers,
    vector_stores,
)
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.registry import Registry, import_plugins
from docqa_core.search_index import active_index

BUILTIN_PROVIDER_MODULES = ("docqa_core.providers.fakes", "docqa_core.providers.routed")


@runtime_checkable
class _Closable(Protocol):
    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Container:
    """The object graph the routes use."""

    llm: LLMProvider
    embedder: Embedder
    vector_store: VectorStore
    reranker: Reranker
    parser: Parser
    chunker: Chunker
    retriever: Retriever
    indexer: Indexer
    answerer: Answerer
    observer: AnswerObserver
    closers: tuple[Callable[[], Awaitable[None]], ...] = field(default=())

    async def aclose(self) -> None:
        """Release provider resources and send the Langfuse events still queued."""
        await self.observer.aclose()
        await self.llm.aclose()
        for close in self.closers:
            await close()


def build_container(settings: Settings, engine: AsyncEngine | None = None) -> Container:
    """Build every provider and service from ``settings``.

    ``engine`` is the ai-api database; ``retrieval.mode=hybrid`` needs it.

    Raises:
        ConfigError: If a provider name is unknown, a parameter is wrong or a plugin is missing.
    """
    import_plugins([*BUILTIN_PROVIDER_MODULES, *settings.plugins])
    chosen = settings.providers
    llm = _create(llms, chosen.llm)
    embedder = _create(embedders, chosen.embedder)
    vector_store = _create(vector_stores, chosen.vector_store)
    reranker = _create(rerankers, chosen.reranker)
    parser = _create(parsers, chosen.parser)
    chunker = _create(chunkers, chosen.chunker)
    classifier = _create(classifiers, chosen.classifier)
    closers: list[Callable[[], Awaitable[None]]] = [
        provider.aclose for provider in (embedder, reranker) if isinstance(provider, _Closable)
    ]
    search: CandidateSearch = VectorSearch(embedder=embedder, vector_store=vector_store)
    answer_cache: AnswerCache | None = None
    speller: QuestionSpeller | None = None
    if settings.retrieval.mode == "hybrid":
        if engine is None:
            raise ConfigError("retrieval.mode=hybrid needs the database engine")
        search, answer_cache = _hybrid(settings, engine, embedder, closers)
        if settings.retrieval.spelling:
            chunks = ChunkStore(engine)
            speller = QuestionSpeller(
                revision=chunks.content_revision,
                terms=chunks.terms,
                metrics=SpellingMetrics.create(),
            )
    retriever = Retriever(search=search, reranker=reranker, speller=speller)
    return Container(
        llm=llm,
        embedder=embedder,
        vector_store=vector_store,
        reranker=reranker,
        parser=parser,
        chunker=chunker,
        retriever=retriever,
        indexer=Indexer(
            parser=parser, chunker=chunker, embedder=embedder, vector_store=vector_store
        ),
        answerer=Answerer(
            retriever=retriever,
            llm=llm,
            settings=settings.answering,
            cache=answer_cache,
            rewriter=QuestionRewriter(llm) if settings.answering.rewrite_weak else None,
            classifier=classifier,
        ),
        observer=AnswerObserver(
            sink=build_sink(settings.langfuse),
            metrics=AnswerMetrics.create(),
            capture_content=settings.langfuse.capture_content,
            environment=settings.env,
        ),
        closers=tuple(closers),
    )


def _hybrid(
    settings: Settings,
    engine: AsyncEngine,
    embedder: Embedder,
    closers: list[Callable[[], Awaitable[None]]],
) -> tuple[CandidateSearch, AnswerCache | None]:
    """Qdrant + Postgres search, with the Redis caches when ``cache.enabled``."""
    qdrant = AsyncQdrantClient(url=settings.qdrant_url, timeout=10)
    closers.append(qdrant.close)
    sessions = make_sessionmaker(engine)
    chunks = ChunkStore(engine)
    answer_cache: AnswerCache | None = None
    if settings.cache.enabled:
        redis = Redis.from_url(settings.redis_url)
        closers.append(redis.aclose)
        lookups = lookups_counter()
        embedder = CachedEmbedder(
            embedder, redis, ttl_s=settings.cache.embedding_ttl_s, lookups=lookups
        )
        answer_cache = AnswerCache(
            redis,
            revision=chunks.content_revision,
            model=f"{settings.providers.llm.model_dump_json()}/{PROMPT_VERSION}",
            ttl_s=settings.cache.answer_ttl_s,
            lookups=lookups,
        )
    search = HybridSearch(
        embedder=embedder,
        chunks=chunks,
        lookup_index=lambda: active_index(sessions),
        open_index=lambda collection: QdrantIndex(qdrant, collection),
        metrics=SearchMetrics.create(),
    )
    return search, answer_cache


def _create[T](registry: Registry[T], chosen: ProviderSettings) -> T:
    return registry.create(chosen.name, **chosen.params)
