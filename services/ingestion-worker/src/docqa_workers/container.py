"""Composition root for the worker: builds providers by name from ``settings.providers``.

The same registries as ai-api, so the worker embeds with whatever embedder is configured: the
deterministic fake in CI, Ollama or an OpenAI-compatible server (llama.cpp, vLLM) for real runs.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docqa_core.config import ProviderSettings, Settings
from docqa_core.providers import chunkers, classifiers, embedders
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.registry import Registry, import_plugins
from docqa_core.search_index import EmbedderSpec, IndexTarget, active_index, resolve_index
from docqa_workers.activities.deletes import DeleteActivities, DeleteDeps
from docqa_workers.activities.ingest import IngestActivities, IngestDeps
from docqa_workers.activities.permissions import PermissionActivities, PermissionDeps
from docqa_workers.object_store import ObjectStore
from docqa_workers.permissions import PermissionStore
from docqa_workers.versions import VersionStore

BUILTIN_PROVIDER_MODULES = ("docqa_core.providers.fakes",)


def build_ingest_activities(
    settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> IngestActivities:
    """Build the ingest activities with their providers, stores and search index.

    Raises:
        ConfigError: If a provider name is unknown, a parameter is wrong or a plugin is missing.
    """
    import_plugins([*BUILTIN_PROVIDER_MODULES, *settings.plugins])
    chosen = settings.providers
    embedder = _create(embedders, chosen.embedder)
    chunker = _create(chunkers, chosen.chunker)
    spec = EmbedderSpec(
        provider=chosen.embedder.name,
        model=embedder.model,
        dimension=embedder.dimension,
        chunker_version=chunker.version,
    )
    qdrant = AsyncQdrantClient(url=settings.qdrant_url, timeout=30)

    async def resolve(embedder_spec: EmbedderSpec) -> IndexTarget:
        return await resolve_index(
            sessions, embedder_spec, prefix=settings.ingest.collection_prefix
        )

    return IngestActivities(
        IngestDeps(
            versions=VersionStore(sessions),
            storage=ObjectStore(settings),
            embedder=embedder,
            chunker=chunker,
            embedder_spec=spec,
            settings=settings.ingest,
            index_for=lambda target: QdrantIndex(qdrant, target.collection),
            resolve_index=resolve,
            classifier=_create(classifiers, chosen.classifier),
        )
    )


@dataclass(frozen=True, slots=True)
class IndexActivities:
    """Activities that change existing points: permission sync and document delete."""

    permissions: PermissionActivities
    deletes: DeleteActivities
    aclose: Callable[[], Awaitable[None]]


def build_index_activities(
    settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> IndexActivities:
    """Build permission sync and delete, sharing one Qdrant client (closed by ``aclose``)."""
    qdrant = AsyncQdrantClient(url=settings.qdrant_url, timeout=30)
    store = PermissionStore(sessions)

    def index_for(target: IndexTarget) -> QdrantIndex:
        return QdrantIndex(qdrant, target.collection)

    async def lookup() -> IndexTarget | None:
        return await active_index(sessions)

    return IndexActivities(
        permissions=PermissionActivities(
            PermissionDeps(store=store, active_index=lookup, index_for=index_for)
        ),
        deletes=DeleteActivities(
            DeleteDeps(is_deleted=store.is_deleted, active_index=lookup, index_for=index_for)
        ),
        aclose=qdrant.close,
    )


def _create[T](registry: Registry[T], chosen: ProviderSettings) -> T:
    return registry.create(chosen.name, **chosen.params)
