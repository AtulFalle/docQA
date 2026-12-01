"""Chunk text in Postgres: the keyword half of hybrid search, and text for vector hits.

Both queries apply the same visibility rule as the Qdrant pre-filter (ADR 0006, section 5):
the principal's tenant (RLS plus an explicit predicate), the document's current version only,
no deleted documents, and an ACL grant to the tenant, the user or one of the user's groups.
Tenant admins skip the ACL grant. Loading vector hits through this rule also drops points whose
ACL payload is stale, so a revoked grant takes effect before Qdrant is re-synced.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from docqa_core.db import make_sessionmaker, set_tenant_context
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import Chunk

# Both queries end in the same visibility predicate (module docstring); keep them in step.
# :admin, :u and :groups come from the principal.
#
# Keyword search: any query term may match (OR), ranked by cover density, so a question written
# as a sentence still finds chunks holding only some of its words. The to_tsvector expression
# must match the index in the 20261201000000_chunks_full_text migration.
_KEYWORD = text(
    "SELECT c.id, ts_rank_cd(to_tsvector('english', c.text), q.query) AS score"
    " FROM (SELECT replace(plainto_tsquery('english', :question)::text, ' & ', ' | ')::tsquery"
    " AS query) q"
    " CROSS JOIN chunks c"
    " JOIN documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id"
    " WHERE to_tsvector('english', c.text) @@ q.query"
    " AND c.tenant_id = :t"
    " AND d.current_version_id = c.document_version_id"
    " AND d.deleted_at IS NULL"
    " AND (CAST(:admin AS boolean) OR EXISTS (SELECT 1 FROM document_acls a"
    " WHERE a.tenant_id = c.tenant_id AND a.document_id = c.document_id"
    " AND (a.principal_type = 'tenant' OR a.user_id = :u"
    " OR a.group_id = ANY (CAST(:groups AS uuid[])))))"
    " ORDER BY score DESC, c.id LIMIT :limit"
)
_LOAD = text(
    "SELECT c.id, c.tenant_id, c.document_id, c.document_version_id, c.ordinal, c.text,"
    " c.page_start, c.page_end, c.section_path"
    " FROM chunks c"
    " JOIN documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id"
    " WHERE c.id = ANY (CAST(:ids AS uuid[]))"
    " AND c.tenant_id = :t"
    " AND d.current_version_id = c.document_version_id"
    " AND d.deleted_at IS NULL"
    " AND (CAST(:admin AS boolean) OR EXISTS (SELECT 1 FROM document_acls a"
    " WHERE a.tenant_id = c.tenant_id AND a.document_id = c.document_id"
    " AND (a.principal_type = 'tenant' OR a.user_id = :u"
    " OR a.group_id = ANY (CAST(:groups AS uuid[])))))"
)


@dataclass(frozen=True, slots=True)
class KeywordHit:
    """One full-text result: the chunk id and its rank. Higher is better."""

    chunk_id: UUID
    score: float


@dataclass(frozen=True, slots=True)
class ChunkStore:
    """Reads chunks through the ai-api database role, inside the principal's tenant."""

    engine: AsyncEngine

    async def keyword_search(
        self, question: str, *, principal: Principal, limit: int
    ) -> list[KeywordHit]:
        """Return up to ``limit`` visible chunk ids that share words with ``question``."""
        async with self._session(principal) as session:
            rows = await session.execute(
                _KEYWORD, {**_visibility(principal), "question": question, "limit": limit}
            )
            return [KeywordHit(chunk_id=row.id, score=float(row.score)) for row in rows]

    async def load(self, ids: Sequence[UUID], *, principal: Principal) -> dict[UUID, Chunk]:
        """Return the visible chunks among ``ids``, by id. Hidden or missing ids are left out."""
        if not ids:
            return {}
        async with self._session(principal) as session:
            rows = await session.execute(_LOAD, {**_visibility(principal), "ids": list(ids)})
            return {row.id: _chunk(row) for row in rows}

    @asynccontextmanager
    async def _session(self, principal: Principal) -> AsyncIterator[AsyncSession]:
        """A read transaction with the RLS tenant set. Closing the session rolls it back."""
        async with make_sessionmaker(self.engine)() as session:
            await set_tenant_context(session, principal.tenant_id, user_id=principal.user_id)
            yield session


def _visibility(principal: Principal) -> dict[str, object]:
    return {
        "t": principal.tenant_id,
        "admin": principal.is_tenant_admin,
        "u": principal.user_id,
        "groups": sorted(principal.group_ids),
    }


def _chunk(row: Row[Any]) -> Chunk:
    return Chunk(
        id=row.id,
        tenant_id=row.tenant_id,
        document_id=row.document_id,
        document_version_id=row.document_version_id,
        ordinal=row.ordinal,
        text=row.text,
        page_start=row.page_start,
        page_end=row.page_end,
        section_path=tuple(row.section_path or ()),
    )
