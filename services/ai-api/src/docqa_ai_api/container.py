"""Composition root: the one place that names concrete providers.

Every provider is built by name from ``settings.providers`` through its registry, so swapping an
implementation is a config change. Built-in fakes are always registered; extra provider modules
come from ``settings.plugins``. Construction errors (unknown name, bad parameter, missing plugin)
raise ``ConfigError`` at startup.
"""

from dataclasses import dataclass

from docqa_ai_api.observability import AnswerMetrics, AnswerObserver, build_sink
from docqa_ai_api.services.answering import Answerer
from docqa_ai_api.services.indexing import Indexer
from docqa_ai_api.services.retrieval import Retriever
from docqa_core.config import ProviderSettings, Settings
from docqa_core.providers import (
    Chunker,
    Embedder,
    LLMProvider,
    Parser,
    Reranker,
    VectorStore,
    chunkers,
    embedders,
    llms,
    parsers,
    rerankers,
    vector_stores,
)
from docqa_core.registry import Registry, import_plugins

BUILTIN_PROVIDER_MODULES = ("docqa_core.providers.fakes",)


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

    async def aclose(self) -> None:
        """Release provider resources and send the Langfuse events still queued."""
        await self.observer.aclose()
        await self.llm.aclose()


def build_container(settings: Settings) -> Container:
    """Build every provider and service from ``settings``.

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
    retriever = Retriever(embedder=embedder, vector_store=vector_store, reranker=reranker)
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
        answerer=Answerer(retriever=retriever, llm=llm, settings=settings.answering),
        observer=AnswerObserver(
            sink=build_sink(settings.langfuse),
            metrics=AnswerMetrics.create(),
            capture_content=settings.langfuse.capture_content,
            environment=settings.env,
        ),
    )


def _create[T](registry: Registry[T], chosen: ProviderSettings) -> T:
    return registry.create(chosen.name, **chosen.params)
