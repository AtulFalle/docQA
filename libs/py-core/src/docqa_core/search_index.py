"""The active search index: one embedding model plus one Qdrant collection (ADR 0006).

The first worker to ingest (or the dev seed) creates the index row and marks it active; ai-api
only reads it. Switching to another
embedding model needs a reindex into a new collection, which is not built yet, so a worker
whose embedder differs from the active index refuses to ingest instead of mixing vectors.
"""

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docqa_core.db.models import SearchIndex
from docqa_core.domain.errors import ConfigError
from docqa_core.value_sets import Distance, SearchIndexStatus

_UNSAFE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class IndexTarget:
    """Where a version's vectors go."""

    index_id: uuid.UUID
    collection: str
    dimension: int


@dataclass(frozen=True, slots=True)
class EmbedderSpec:
    """The configured embedder, as recorded on the index."""

    provider: str
    model: str
    dimension: int
    chunker_version: str


def index_name(spec: EmbedderSpec) -> str:
    """A stable name for an index of this embedder, safe as a Qdrant collection suffix."""
    raw = f"{spec.provider}_{spec.model}_{spec.dimension}".lower()
    return _UNSAFE.sub("_", raw).strip("_")[:80]


async def active_index(sessions: async_sessionmaker[AsyncSession]) -> IndexTarget | None:
    """Return the active index, or ``None`` while nothing has been ingested yet."""
    async with sessions() as session:
        active = await session.scalar(
            select(SearchIndex).where(SearchIndex.status == SearchIndexStatus.ACTIVE.value)
        )
    if active is None:
        return None
    return IndexTarget(
        index_id=active.id, collection=active.qdrant_collection, dimension=active.dimension
    )


async def resolve_index(
    sessions: async_sessionmaker[AsyncSession], spec: EmbedderSpec, *, prefix: str
) -> IndexTarget:
    """Return the active index, creating it if there is none.

    Raises:
        ConfigError: If the active index uses another embedding model or vector size.
    """
    for _ in range(2):  # a concurrent worker may create it first; then read theirs
        try:
            async with sessions() as session, session.begin():
                active = await session.scalar(
                    select(SearchIndex).where(SearchIndex.status == SearchIndexStatus.ACTIVE.value)
                )
                if active is not None:
                    return _check(active, spec)
                return await _create(session, spec, prefix)
        except IntegrityError:
            continue
    raise ConfigError("could not create or read the active search index")


async def _create(session: AsyncSession, spec: EmbedderSpec, prefix: str) -> IndexTarget:
    name = index_name(spec)
    row = SearchIndex(
        name=name,
        embedding_provider=spec.provider,
        embedding_model=spec.model,
        dimension=spec.dimension,
        distance=Distance.COSINE.value,
        qdrant_collection=f"{prefix}_{name}",
        chunker_version=spec.chunker_version,
        status=SearchIndexStatus.ACTIVE.value,
    )
    session.add(row)
    await session.flush()
    return IndexTarget(index_id=row.id, collection=row.qdrant_collection, dimension=row.dimension)


def _check(active: SearchIndex, spec: EmbedderSpec) -> IndexTarget:
    same = (
        active.embedding_provider == spec.provider
        and active.embedding_model == spec.model
        and active.dimension == spec.dimension
    )
    if not same:
        raise ConfigError(
            f"the active search index {active.name!r} uses {active.embedding_provider} "
            f"{active.embedding_model} ({active.dimension}); this worker embeds with "
            f"{spec.provider} {spec.model} ({spec.dimension}). Reindexing is not supported yet."
        )
    return IndexTarget(
        index_id=active.id, collection=active.qdrant_collection, dimension=active.dimension
    )
