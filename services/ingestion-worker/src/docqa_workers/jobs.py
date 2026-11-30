"""The ``jobs`` rows the worker admits, starts and finishes (ADR 0006: Postgres is the record).

Admission is the one cross-tenant read, done by ``admit_jobs()``; every other statement runs
with the job's tenant set as the RLS context.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docqa_core.db.models import Job
from docqa_core.db.session import set_tenant_context
from docqa_core.value_sets import JobKind, JobStatus

_ERROR_MESSAGE_CHARS = 500


@dataclass(frozen=True, slots=True)
class AdmittedJob:
    """A job ``admit_jobs()`` just moved to running."""

    job_id: uuid.UUID
    tenant_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class JobTarget:
    """What an admitted job acts on."""

    job_id: uuid.UUID
    tenant_id: uuid.UUID
    kind: JobKind
    document_id: uuid.UUID | None
    document_version_id: uuid.UUID | None


class JobStore:
    """Reads and writes ``jobs`` for the dispatcher and the workflows."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Use ``sessions`` for every transaction."""
        self._sessions = sessions

    async def admit(self, *, per_tenant: int, global_limit: int) -> list[AdmittedJob]:
        """Claim queued jobs fairly between tenants and mark them running."""
        async with self._sessions() as session, session.begin():
            rows = await session.execute(
                text("SELECT job_id, job_tenant_id FROM admit_jobs(:per_tenant, :global_limit)"),
                {"per_tenant": per_tenant, "global_limit": global_limit},
            )
            return [AdmittedJob(job_id=r.job_id, tenant_id=r.job_tenant_id) for r in rows]

    async def target(self, job: AdmittedJob) -> JobTarget | None:
        """Load what the job acts on, or None if the row is gone."""
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, job.tenant_id)
            row = (
                await session.execute(select(Job).where(Job.id == job.job_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            return JobTarget(
                job_id=row.id,
                tenant_id=row.tenant_id,
                kind=JobKind(row.kind),
                document_id=row.document_id,
                document_version_id=row.document_version_id,
            )

    async def started(self, job: AdmittedJob, *, workflow_id: str, run_id: str | None) -> None:
        """Record the workflow that runs the job."""
        await self._update(
            job.tenant_id,
            job.job_id,
            workflow_id=workflow_id,
            run_id=run_id,
            started_at=datetime.now(UTC),
            step="started",
            attempt=Job.attempt + 1,
        )

    async def requeue(self, job: AdmittedJob) -> None:
        """Give an admitted job back to the queue when its workflow could not start."""
        await self._update(
            job.tenant_id, job.job_id, status=JobStatus.QUEUED.value, admitted_at=None
        )

    async def finish(
        self,
        *,
        tenant_id: uuid.UUID,
        job_id: uuid.UUID,
        status: JobStatus,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Mark the job finished. Safe to repeat: the last write wins."""
        await self._update(
            tenant_id,
            job_id,
            status=status.value,
            step="done" if status is JobStatus.SUCCEEDED else "failed",
            error_code=error_code,
            error_message=(error_message or "")[:_ERROR_MESSAGE_CHARS] or None,
            finished_at=datetime.now(UTC),
        )

    async def _update(self, tenant_id: uuid.UUID, job_id: uuid.UUID, **values: object) -> None:
        async with self._sessions() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            await session.execute(update(Job).where(Job.id == job_id).values(**values))
