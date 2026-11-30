"""Activities that record a job's outcome in Postgres."""

import uuid
from dataclasses import dataclass

from temporalio import activity

from docqa_core.value_sets import JobStatus
from docqa_workers.jobs import JobStore


@dataclass
class FinishJobInput:
    """How a job's workflow ended."""

    tenant_id: str
    job_id: str
    status: str
    error_code: str | None = None
    error_message: str | None = None


class JobActivities:
    """Job bookkeeping, bound to a ``JobStore`` when the worker starts."""

    def __init__(self, jobs: JobStore) -> None:
        """Use ``jobs`` for every write."""
        self._jobs = jobs

    @activity.defn(name="finish_job")
    async def finish_job(self, params: FinishJobInput) -> None:
        """Mark the job succeeded or failed. Safe to retry."""
        await self._jobs.finish(
            tenant_id=uuid.UUID(params.tenant_id),
            job_id=uuid.UUID(params.job_id),
            status=JobStatus(params.status),
            error_code=params.error_code,
            error_message=params.error_message,
        )
