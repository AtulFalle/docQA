"""Document delete, step 1 (ADR 0006 §4.4): remove a deleted document's vectors from Qdrant.

The backend has already hidden the document (``deleted_at``) and its versions, so lists and
search stop showing it at once; this removes its points so nothing of it stays in the vector
index. Rows, chunks and the raw file stay until the purge after ``purge_after``. Idempotent:
deleting points that are already gone is a no-op, so retries are safe.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from temporalio import activity

from docqa_core.logging import get_logger
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.search_index import IndexTarget

log = get_logger(__name__)


@dataclass
class DeleteInput:
    """Which document to remove from the index, and the job that asked for it."""

    job_id: str
    tenant_id: str
    document_id: str


@dataclass
class DeleteResult:
    """Whether points were removed; False when the document is no longer deleted."""

    removed: bool


@dataclass(frozen=True, slots=True)
class DeleteDeps:
    """What the delete needs: whether the document is still deleted, and the active index."""

    is_deleted: Callable[[uuid.UUID, uuid.UUID], Awaitable[bool]]
    active_index: Callable[[], Awaitable[IndexTarget | None]]
    index_for: Callable[[IndexTarget], QdrantIndex]


class DeleteActivities:
    """The vector delete step, bound to its dependencies when the worker starts."""

    def __init__(self, deps: DeleteDeps) -> None:
        """Use ``deps`` for every delete."""
        self._deps = deps

    @activity.defn(name="delete_document_vectors")
    async def delete_document_vectors(self, params: DeleteInput) -> DeleteResult:
        """Remove every point of the document, unless it was restored meanwhile."""
        tenant_id = uuid.UUID(params.tenant_id)
        document_id = uuid.UUID(params.document_id)
        if not await self._deps.is_deleted(tenant_id, document_id):
            return DeleteResult(removed=False)
        target = await self._deps.active_index()
        if target is not None:
            await self._deps.index_for(target).delete_document(
                tenant_id=tenant_id, document_id=document_id
            )
        log.info("documents.vectors_deleted", job_id=params.job_id, document_id=params.document_id)
        return DeleteResult(removed=True)
