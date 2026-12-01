"""Document delete workflow: remove the vectors, then record the job's outcome (ADR 0006 §4.4)."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from docqa_core.value_sets import JobStatus
    from docqa_workers.activities.deletes import DeleteActivities, DeleteInput, DeleteResult
    from docqa_workers.activities.jobs import FinishJobInput, JobActivities

__all__ = ["DeleteDocumentWorkflow", "DeleteInput", "DeleteResult"]

RETRY_POLICY = RetryPolicy(
    maximum_attempts=10,
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=1),
)
FINISH_RETRY_POLICY = RetryPolicy(
    maximum_attempts=20,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(minutes=1),
)
DELETE_TIMEOUT = timedelta(minutes=5)


@workflow.defn
class DeleteDocumentWorkflow:
    """Removes a deleted document's vectors, then marks the job succeeded or failed."""

    @workflow.run
    async def run(self, params: DeleteInput) -> DeleteResult:
        """Delete, retrying transient failures, then record the job's outcome."""
        try:
            result: DeleteResult = await workflow.execute_activity_method(
                DeleteActivities.delete_document_vectors,
                params,
                start_to_close_timeout=DELETE_TIMEOUT,
                retry_policy=RETRY_POLICY,
            )
        except ActivityError as exc:
            await self._finish(params, JobStatus.FAILED, "delete_failed", str(exc)[:500])
            raise
        await self._finish(params, JobStatus.SUCCEEDED)
        return result

    async def _finish(
        self,
        params: DeleteInput,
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
