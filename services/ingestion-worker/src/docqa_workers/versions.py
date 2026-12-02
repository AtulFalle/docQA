"""Postgres side of ingesting one document version (ADR 0006: Postgres owns the text).

Every statement runs with the version's tenant as the RLS context. Writes are idempotent:
chunks upsert on ``(tenant_id, document_version_id, ordinal)``, so a retried batch replaces its
rows instead of adding more.
"""

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Integer, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docqa_core.db.models import (
    Chunk as ChunkRow,
)
from docqa_core.db.models import (
    Document,
    DocumentAcl,
    DocumentVersion,
    DocumentVersionIndex,
    Job,
    TenantSettings,
    UploadSession,
)
from docqa_core.db.session import set_tenant_context
from docqa_core.domain.documents import Chunk
from docqa_core.domain.errors import DocumentRejectedError, NotFoundError
from docqa_core.spelling import vocabulary
from docqa_core.value_sets import IndexEntryStatus, RejectionReason, VersionStatus

_MESSAGE_CHARS = 500
# One statement for any number of terms (arrays, not a parameter per row).
_ADD_TERMS = text(
    "INSERT INTO tenant_terms (tenant_id, term, frequency)"
    " SELECT :t, term, n FROM unnest(CAST(:terms AS varchar[]), CAST(:counts AS integer[]))"
    " AS v(term, n)"
    " ON CONFLICT (tenant_id, term) DO UPDATE"
    " SET frequency = tenant_terms.frequency + EXCLUDED.frequency"
)
# The ADR 0006 duplicate rule: one live version per content hash in a tenant.
DUPLICATE_CONSTRAINT = "uq_document_versions_tenant_id_content_hash"


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return name if isinstance(name, str) else None


@dataclass(frozen=True, slots=True)
class VersionContext:
    """What ingesting a version needs to know, loaded once."""

    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    title: str
    status: VersionStatus
    quarantine_key: str | None
    object_key: str | None
    size_bytes: int
    declared_mime: str | None
    declared_sha256: str | None
    acl_principals: tuple[str, ...]
    max_pages: int | None
    max_chunks: int | None


@dataclass(frozen=True, slots=True)
class Extracted:
    """What the prepare step learned about the stored file."""

    content_hash: str
    detected_mime: str
    object_key: str
    page_count: int
    parser: str


def acl_principal(
    principal_type: str, user_id: uuid.UUID | None, group_id: uuid.UUID | None
) -> str:
    """The Qdrant principal string for one ACL row, as the backend builds them for queries."""
    if principal_type == "user" and user_id is not None:
        return f"u:{user_id}"
    if principal_type == "group" and group_id is not None:
        return f"g:{group_id}"
    return "t"


class VersionStore:
    """Reads and writes one version's rows."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Use ``sessions`` for every transaction."""
        self._sessions = sessions

    async def context(self, tenant_id: uuid.UUID, version_id: uuid.UUID) -> VersionContext:
        """Load the version, its document, ACL principals, declared hash and tenant limits.

        Raises:
            NotFoundError: If the version is gone.
        """
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            row = (
                await session.execute(
                    select(DocumentVersion, Document.title)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(DocumentVersion.id == version_id)
                )
            ).one_or_none()
            if row is None:
                raise NotFoundError(f"document version {version_id} not found")
            version, title = row
            principals = await document_principals(session, version.document_id)
            declared = await session.scalar(
                select(UploadSession.declared_sha256).where(
                    UploadSession.document_version_id == version_id
                )
            )
            limits = await session.get(TenantSettings, tenant_id)
            return VersionContext(
                tenant_id=tenant_id,
                document_id=version.document_id,
                version_id=version_id,
                title=title,
                status=VersionStatus(version.status),
                quarantine_key=version.quarantine_key,
                object_key=version.object_key,
                size_bytes=version.size_bytes,
                declared_mime=version.declared_mime,
                declared_sha256=declared,
                acl_principals=principals,
                max_pages=limits.max_pages_per_document if limits else None,
                max_chunks=limits.max_chunks_per_version if limits else None,
            )

    async def start_processing(self, ctx: VersionContext, extracted: Extracted) -> None:
        """Record the checked file and move the version to ``processing``.

        Raises:
            DocumentRejectedError: ``duplicate`` when another live version has the same content.
        """
        try:
            await self._update_version(
                ctx,
                status=VersionStatus.PROCESSING.value,
                content_hash=extracted.content_hash,
                detected_mime=extracted.detected_mime,
                object_key=extracted.object_key,
                quarantine_key=None,
                page_count=extracted.page_count,
                parser=extracted.parser,
                extract_started_at=datetime.now(UTC),
            )
        except IntegrityError as exc:
            if _constraint(exc) != DUPLICATE_CONSTRAINT:
                raise
            raise DocumentRejectedError(
                RejectionReason.DUPLICATE, "the same content is already uploaded"
            ) from exc

    async def save_chunks(self, ctx: VersionContext, chunks: Sequence[Chunk], chunker: str) -> None:
        """Insert or replace chunk rows by ordinal, and add their words to the tenant's terms.

        Term frequencies are approximate: a retried batch counts its words again, which only
        nudges how spelling correction ranks candidates.
        """
        if not chunks:
            return
        rows = [_chunk_row(chunk, chunker) for chunk in chunks]
        statement = insert(ChunkRow).values(rows)
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "document_version_id", "ordinal"],
            set_={
                column: statement.excluded[column]
                for column in (
                    "id",
                    "text",
                    "text_hash",
                    "token_count",
                    "page_start",
                    "page_end",
                    "section_path",
                    "chunker_version",
                    "flagged",
                )
            },
        )
        counts = vocabulary(chunk.text for chunk in chunks)
        terms = sorted(counts)  # one lock order, so concurrent batches of a tenant cannot deadlock
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, ctx.tenant_id)
            await session.execute(statement)
            await session.execute(
                _ADD_TERMS,
                {"t": ctx.tenant_id, "terms": terms, "counts": [counts[t] for t in terms]},
            )

    async def progress(
        self, ctx: VersionContext, job_id: uuid.UUID, *, step: str, current: int, total: int
    ) -> None:
        """Record how far the job is, for example ``extract 640 / 2000``."""
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, ctx.tenant_id)
            await session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(step=step, progress_current=current, progress_total=total)
            )

    async def finish(self, ctx: VersionContext, *, chunk_count: int, index_id: uuid.UUID) -> None:
        """Drop chunks past the last ordinal, mark the version ready and make it current.

        ``injection_risk_score`` becomes the share of the version's chunks that screening
        flagged (0 to 1).
        """
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, ctx.tenant_id)
            await session.execute(
                delete(ChunkRow).where(
                    ChunkRow.document_version_id == ctx.version_id,
                    ChunkRow.ordinal >= chunk_count,
                )
            )
            await session.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.document_id == ctx.document_id,
                    DocumentVersion.id != ctx.version_id,
                    DocumentVersion.status == VersionStatus.READY.value,
                    DocumentVersion.superseded_at.is_(None),
                )
                .values(superseded_at=now)
            )
            await session.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == ctx.version_id)
                .values(
                    status=VersionStatus.READY.value,
                    ingested_at=now,
                    injection_risk_score=_flagged_share(ctx.version_id),
                )
            )
            await session.execute(
                update(Document)
                .where(Document.id == ctx.document_id)
                .values(current_version_id=ctx.version_id)
            )
            await _index_entry(session, ctx, index_id, chunk_count, now)

    async def reject(self, ctx: VersionContext, reason: RejectionReason, message: str) -> None:
        """Mark the version rejected. Never retried."""
        await self._update_version(
            ctx,
            status=VersionStatus.REJECTED.value,
            rejection_reason=reason.value,
            error_message=message[:_MESSAGE_CHARS],
        )

    async def fail(self, ctx: VersionContext, code: str, message: str) -> None:
        """Mark the version failed after retries; the user may retry it."""
        await self._update_version(
            ctx,
            status=VersionStatus.FAILED.value,
            error_code=code[:64],
            error_message=message[:_MESSAGE_CHARS],
        )

    async def _update_version(self, ctx: VersionContext, **values: object) -> None:
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, ctx.tenant_id)
            await session.execute(
                update(DocumentVersion).where(DocumentVersion.id == ctx.version_id).values(**values)
            )


async def document_principals(session: AsyncSession, document_id: uuid.UUID) -> tuple[str, ...]:
    """The principal set of a document's grants, as Qdrant points carry it (sorted, unique)."""
    rows = await session.execute(
        select(DocumentAcl.principal_type, DocumentAcl.user_id, DocumentAcl.group_id).where(
            DocumentAcl.document_id == document_id
        )
    )
    return tuple(sorted({acl_principal(*row) for row in rows}))


async def _index_entry(
    session: AsyncSession,
    ctx: VersionContext,
    index_id: uuid.UUID,
    chunk_count: int,
    now: datetime,
) -> None:
    values = {
        "tenant_id": ctx.tenant_id,
        "document_version_id": ctx.version_id,
        "index_id": index_id,
        "status": IndexEntryStatus.INDEXED.value,
        "chunk_count": chunk_count,
        "embedded_count": chunk_count,
        "indexed_at": now,
    }
    statement = insert(DocumentVersionIndex).values(values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["tenant_id", "document_version_id", "index_id"],
            set_={
                k: statement.excluded[k]
                for k in ("status", "chunk_count", "embedded_count", "indexed_at")
            },
        )
    )


def _chunk_row(chunk: Chunk, chunker: str) -> dict[str, object]:
    return {
        "id": chunk.id,
        "tenant_id": chunk.tenant_id,
        "document_id": chunk.document_id,
        "document_version_id": chunk.document_version_id,
        "ordinal": chunk.ordinal,
        "text": chunk.text,
        "text_hash": hashlib.sha256(chunk.text.encode("utf-8")).hexdigest(),
        "token_count": len(chunk.text.split()),
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "section_path": list(chunk.section_path),
        "chunker_version": chunker,
        "flagged": chunk.flagged,
    }


def _flagged_share(version_id: uuid.UUID) -> object:
    """The share of a version's chunks that are flagged, as a scalar subquery (NULL if none)."""
    return (
        select(func.avg(ChunkRow.flagged.cast(Integer)))
        .where(ChunkRow.document_version_id == version_id)
        .scalar_subquery()
    )
