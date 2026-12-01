"""Writes chunk vectors to one Qdrant collection (one ``search_indexes`` row, ADR 0006).

Points carry ids, vectors and filter fields only; Postgres owns the text. The point id is the
chunk id, so re-indexing a batch overwrites its points instead of adding duplicates. Search
filters on ``tenant_id`` and ``acl_principals`` before ranking (Discussion #164, PR 6).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from qdrant_client import AsyncQdrantClient, models

from docqa_core.domain.access import Principal
from docqa_core.domain.documents import Chunk
from docqa_core.domain.errors import ConfigError, InvalidInputError
from docqa_core.value_sets import Distance

_DISTANCES = {
    Distance.COSINE: models.Distance.COSINE,
    Distance.DOT: models.Distance.DOT,
    Distance.EUCLID: models.Distance.EUCLID,
}
# Payload fields search filters on; each gets a keyword index.
_KEYWORD_FIELDS = ("tenant_id", "document_id", "document_version_id", "acl_principals")


@dataclass(frozen=True, slots=True)
class VectorHit:
    """One search result: the chunk id and its similarity. Postgres holds the rest."""

    chunk_id: UUID
    score: float


def visibility_filter(principal: Principal) -> models.Filter:
    """The pre-filter for ``principal``: its tenant, and its principal set unless it is an admin.

    The same rule as ``Principal.can_access`` and the Postgres keyword search, applied inside
    the vector search so hidden chunks never affect ranking (ADR 0006, section 5).
    """
    conditions: list[models.Condition] = [
        models.FieldCondition(
            key="tenant_id", match=models.MatchValue(value=str(principal.tenant_id))
        )
    ]
    if not principal.is_tenant_admin:
        conditions.append(
            models.FieldCondition(
                key="acl_principals", match=models.MatchAny(any=list(principal.acl_principals()))
            )
        )
    return models.Filter(must=conditions)


def point_payload(chunk: Chunk) -> dict[str, object]:
    """The filter fields stored with a chunk's vector. No text: Postgres owns it."""
    return {
        "tenant_id": str(chunk.tenant_id),
        "document_id": str(chunk.document_id),
        "document_version_id": str(chunk.document_version_id),
        "ordinal": chunk.ordinal,
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "acl_principals": list(chunk.acl_principals),
    }


class QdrantIndex:
    """One collection: create it, write and search a version's points, delete them."""

    def __init__(self, client: AsyncQdrantClient, collection: str) -> None:
        """Use ``collection`` through ``client``."""
        self._client = client
        self.collection = collection

    async def ensure_collection(self, *, dimension: int, distance: Distance) -> None:
        """Create the collection and its payload indexes if missing.

        Raises:
            ConfigError: If the collection exists with another vector size.
        """
        if await self._client.collection_exists(self.collection):
            info = await self._client.get_collection(self.collection)
            vectors = info.config.params.vectors
            size = vectors.size if isinstance(vectors, models.VectorParams) else None
            if size != dimension:
                raise ConfigError(
                    f"Qdrant collection {self.collection!r} holds {size}-dimension vectors, "
                    f"but the embedder returns {dimension}"
                )
            return
        await self._client.create_collection(
            self.collection,
            vectors_config=models.VectorParams(size=dimension, distance=_DISTANCES[distance]),
        )
        for field in _KEYWORD_FIELDS:
            await self._client.create_payload_index(
                self.collection, field, field_schema=models.PayloadSchemaType.KEYWORD
            )
        await self._client.create_payload_index(
            self.collection, "ordinal", field_schema=models.PayloadSchemaType.INTEGER
        )

    async def upsert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> None:
        """Insert or replace one point per chunk.

        Raises:
            InvalidInputError: If the counts differ.
        """
        if len(chunks) != len(vectors):
            raise InvalidInputError(f"{len(chunks)} chunks but {len(vectors)} vectors")
        if not chunks:
            return
        points = [
            models.PointStruct(id=str(chunk.id), vector=list(vector), payload=point_payload(chunk))
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        await self._client.upsert(self.collection, points=points, wait=True)

    async def search(
        self, vector: Sequence[float], *, principal: Principal, limit: int
    ) -> list[VectorHit]:
        """Return up to ``limit`` chunk ids visible to ``principal``, most similar first."""
        result = await self._client.query_points(
            self.collection,
            query=list(vector),
            query_filter=visibility_filter(principal),
            limit=limit,
            with_payload=False,
        )
        return [
            VectorHit(chunk_id=UUID(str(point.id)), score=point.score) for point in result.points
        ]

    async def set_document_principals(
        self, *, tenant_id: UUID, document_id: UUID, principals: Sequence[str]
    ) -> None:
        """Replace ``acl_principals`` on every point of one document (permission sync)."""
        await self._client.set_payload(
            self.collection,
            payload={"acl_principals": list(principals)},
            points=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="tenant_id", match=models.MatchValue(value=str(tenant_id))
                        ),
                        models.FieldCondition(
                            key="document_id", match=models.MatchValue(value=str(document_id))
                        ),
                    ]
                )
            ),
            wait=True,
        )

    async def delete_document(self, *, tenant_id: UUID, document_id: UUID) -> None:
        """Delete every point of one document, all versions (document delete)."""
        await self._client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="tenant_id", match=models.MatchValue(value=str(tenant_id))
                        ),
                        models.FieldCondition(
                            key="document_id", match=models.MatchValue(value=str(document_id))
                        ),
                    ]
                )
            ),
            wait=True,
        )

    async def delete_tenant(self, tenant_id: UUID) -> None:
        """Delete every point of one tenant (the dev seed replaces whole tenants)."""
        await self._client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="tenant_id", match=models.MatchValue(value=str(tenant_id))
                        )
                    ]
                )
            ),
            wait=True,
        )

    async def delete_version(
        self, *, tenant_id: UUID, document_version_id: UUID, from_ordinal: int = 0
    ) -> None:
        """Delete a version's points with ``ordinal >= from_ordinal`` (all of them by default)."""
        conditions: list[models.Condition] = [
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=str(tenant_id))),
            models.FieldCondition(
                key="document_version_id",
                match=models.MatchValue(value=str(document_version_id)),
            ),
        ]
        if from_ordinal > 0:
            conditions.append(
                models.FieldCondition(key="ordinal", range=models.Range(gte=from_ordinal))
            )
        await self._client.delete(
            self.collection,
            points_selector=models.FilterSelector(filter=models.Filter(must=conditions)),
            wait=True,
        )

    async def count_version(self, *, tenant_id: UUID, document_version_id: UUID) -> int:
        """How many points a version has (for checks and reconciliation)."""
        result = await self._client.count(
            self.collection,
            count_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="tenant_id", match=models.MatchValue(value=str(tenant_id))
                    ),
                    models.FieldCondition(
                        key="document_version_id",
                        match=models.MatchValue(value=str(document_version_id)),
                    ),
                ]
            ),
            exact=True,
        )
        return result.count

    async def aclose(self) -> None:
        """Close the client."""
        await self._client.close()
