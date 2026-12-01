"""Permission sync workflow against Temporal's test server, with recording activities."""

import uuid

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from docqa_workers.activities.jobs import FinishJobInput
from docqa_workers.activities.permissions import SyncInput, SyncResult
from docqa_workers.workflows.permissions import PermissionSyncWorkflow

INPUT = SyncInput(job_id="j1", tenant_id="t1", document_id="d1")
QUEUE = "test-permissions"

pytestmark = pytest.mark.integration


async def run(*, fail: bool) -> list[FinishJobInput]:
    finished: list[FinishJobInput] = []

    @activity.defn(name="sync_permissions")
    async def sync(params: SyncInput) -> SyncResult:
        if fail:
            raise ApplicationError("qdrant down", non_retryable=True)
        return SyncResult(revision=3)

    @activity.defn(name="finish_job")
    async def finish(params: FinishJobInput) -> None:
        finished.append(params)

    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[PermissionSyncWorkflow],
            activities=[sync, finish],
        ),
    ):
        if fail:
            with pytest.raises(WorkflowFailureError):
                await env.client.execute_workflow(
                    PermissionSyncWorkflow.run,
                    INPUT,
                    id=f"sync-{uuid.uuid4().hex}",
                    task_queue=QUEUE,
                )
        else:
            result = await env.client.execute_workflow(
                PermissionSyncWorkflow.run, INPUT, id=f"sync-{uuid.uuid4().hex}", task_queue=QUEUE
            )
            assert result.revision == 3
    return finished


async def test_a_sync_marks_the_job_succeeded() -> None:
    (finished,) = await run(fail=False)
    assert (finished.job_id, finished.status) == ("j1", "succeeded")


async def test_a_failed_sync_marks_the_job_failed() -> None:
    (finished,) = await run(fail=True)
    assert (finished.status, finished.error_code) == ("failed", "sync_failed")
