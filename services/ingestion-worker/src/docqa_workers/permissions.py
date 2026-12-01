"""Postgres side of permission sync and delete: a document's grants, sync progress, delete mark.

``documents.acl_revision`` goes up with every grant change; ``acl_synced_revision`` records the
revision whose principals the vector index holds. Each read and write runs in the document's
tenant (RLS).
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docqa_core.db import set_tenant_context
from docqa_core.db.models import Document
from docqa_workers.versions import document_principals


@dataclass(frozen=True, slots=True)
class GrantSnapshot:
    """A document's principal set at one ACL revision."""

    revision: int
    principals: tuple[str, ...]


class PermissionStore:
    """Reads grants and delete marks, and records sync progress."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Use ``sessions`` for every transaction."""
        self._sessions = sessions

    async def snapshot(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> GrantSnapshot | None:
        """The document's revision and principals, read together; None if it is gone."""
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            revision = await session.scalar(
                select(Document.acl_revision).where(
                    Document.id == document_id, Document.deleted_at.is_(None)
                )
            )
            if revision is None:
                return None
            principals = await document_principals(session, document_id)
            return GrantSnapshot(revision=revision, principals=principals)

    async def is_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool:
        """Whether the document exists and is marked deleted (``deleted_at`` set)."""
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            deleted_at = await session.scalar(
                select(Document.deleted_at).where(Document.id == document_id)
            )
            return deleted_at is not None

    async def mark_synced(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, revision: int
    ) -> None:
        """Record that Qdrant holds ``revision``. Never moves backwards (syncs may overlap)."""
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            await session.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(acl_synced_revision=func.greatest(Document.acl_synced_revision, revision))
            )
