"""Document ingestion workflow: prepare, index page batches, finalize (ADR 0006 §4.1 and §8).

Deterministic: it only orders activities and passes small values between them. Temporal
records each finished batch, so after a worker crash the workflow resumes at the next batch
instead of starting over. A rejection (encrypted, too many pages, duplicate, ...) marks the
version rejected and is never retried; any other failure marks it failed after retries.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from docqa_core.domain.documents import Heading
    from docqa_core.ingestion import batches
    from docqa_core.value_sets import JobStatus
    from docqa_workers.activities.ingest import (
        REJECTED,
        BatchInput,
        FinalizeInput,
        IngestActivities,
        IngestInput,
        IngestResult,
        OutcomeInput,
        Prepared,
    )
    from docqa_workers.activities.jobs import FinishJobInput, JobActivities

__all__ = ["IngestDocumentWorkflow", "IngestInput", "IngestResult"]

RETRY_POLICY = RetryPolicy(
    maximum_attempts=5,
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=1),
)
# Bookkeeping must not give up quickly: the job holds a running slot until it is recorded.
FINISH_RETRY_POLICY = RetryPolicy(
    maximum_attempts=20,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(minutes=1),
)
# Downloading and hashing up to 1 GiB, then counting pages.
PREPARE_TIMEOUT = timedelta(minutes=30)
# One batch of pages: read, chunk, embed, store. Heartbeats show it is alive.
BATCH_TIMEOUT = timedelta(minutes=15)
HEARTBEAT_TIMEOUT = timedelta(minutes=5)
SHORT_TIMEOUT = timedelta(minutes=2)


def _failure(exc: ActivityError) -> tuple[str | None, str, str]:
    """(rejection reason or None, error code, message) for a failed step."""
    cause = exc.cause
    if isinstance(cause, ApplicationError):
        if cause.type == REJECTED and cause.details:
            reason = str(cause.details[0])
            return reason, reason, cause.message
        return None, (cause.type or "activity_failed")[:64], cause.message
    return None, "activity_failed", str(exc)


@workflow.defn
class IngestDocumentWorkflow:
    """Turns one uploaded version into chunks in Postgres and vectors in Qdrant."""

    @workflow.run
    async def run(self, params: IngestInput) -> IngestResult:
        """Run every step, then record the version's and the job's outcome."""
        try:
            stages = await self._ingest(params)
        except ActivityError as exc:
            reason, code, message = _failure(exc)
            await self._record(params, reason, code, message)
            await self._finish(params, JobStatus.FAILED, code, message)
            raise
        await self._finish(params, JobStatus.SUCCEEDED)
        return IngestResult(document_version_id=params.document_version_id, stages_completed=stages)

    async def _ingest(self, params: IngestInput) -> list[str]:
        prepared: Prepared = await workflow.execute_activity_method(
            IngestActivities.prepare_version,
            params,
            start_to_close_timeout=PREPARE_TIMEOUT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )
        ordinal = 0
        headings: list[Heading] = []
        for first, last in batches(prepared.page_count, prepared.batch_pages):
            result = await workflow.execute_activity_method(
                IngestActivities.index_batch,
                BatchInput(params, prepared, first, last, ordinal, headings),
                start_to_close_timeout=BATCH_TIMEOUT,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=RETRY_POLICY,
            )
            ordinal, headings = result.next_ordinal, result.headings
        await workflow.execute_activity_method(
            IngestActivities.finalize_version,
            FinalizeInput(params, ordinal),
            start_to_close_timeout=SHORT_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )
        return ["prepare", "index", "finalize"]

    async def _record(
        self, params: IngestInput, reason: str | None, code: str, message: str
    ) -> None:
        await workflow.execute_activity_method(
            IngestActivities.record_outcome,
            OutcomeInput(params, reason, code, message),
            start_to_close_timeout=SHORT_TIMEOUT,
            retry_policy=FINISH_RETRY_POLICY,
        )

    async def _finish(
        self,
        params: IngestInput,
        status: JobStatus,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        await workflow.execute_activity_method(
            JobActivities.finish_job,
            FinishJobInput(
                tenant_id=params.tenant_id,
                job_id=params.job_id,
                status=status.value,
                error_code=error_code,
                error_message=error_message,
            ),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=FINISH_RETRY_POLICY,
        )
