"""Document ingestion workflow."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from docqa_core.value_sets import JobStatus
    from docqa_workers.activities.ingest import (
        IngestInput,
        IngestResult,
        chunk_document,
        embed_chunks,
        extract_document,
        index_chunks,
        validate_document,
    )
    from docqa_workers.activities.jobs import FinishJobInput, JobActivities

__all__ = ["IngestDocumentWorkflow", "IngestInput", "IngestResult"]

RETRY_POLICY = RetryPolicy(
    maximum_attempts=5,
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    non_retryable_error_types=["ValidationError"],
)


# Recording the outcome must not give up quickly: the job holds a running slot until it does.
FINISH_RETRY_POLICY = RetryPolicy(
    maximum_attempts=20,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(minutes=1),
)


def _error_code(exc: ActivityError) -> str:
    """A stable code for the job row: the failing error's type, or ``activity_failed``."""
    cause = exc.cause
    if isinstance(cause, ApplicationError) and cause.type:
        return cause.type[:64]
    return "activity_failed"


@workflow.defn
class IngestDocumentWorkflow:
    """Runs the ingestion stages sequentially with retries."""

    @workflow.run
    async def run(self, params: IngestInput) -> IngestResult:
        """Run every stage, then record the job's outcome (also when a stage fails)."""
        try:
            result = await self._stages(params)
        except ActivityError as exc:
            await self._finish(params, JobStatus.FAILED, _error_code(exc), str(exc.cause or exc))
            raise
        await self._finish(params, JobStatus.SUCCEEDED)
        return result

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

    async def _stages(self, params: IngestInput) -> IngestResult:
        completed: list[str] = []
        for activity_fn in (
            validate_document,
            extract_document,
            chunk_document,
            embed_chunks,
            index_chunks,
        ):
            stage: str = await workflow.execute_activity(
                activity_fn,
                params,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=RETRY_POLICY,
            )
            completed.append(stage)
        return IngestResult(
            document_version_id=params.document_version_id, stages_completed=completed
        )
