import uuid

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from docqa_workers.activities.ingest import ALL_ACTIVITIES, IngestInput
from docqa_workers.activities.jobs import FinishJobInput
from docqa_workers.workflows.ingest import IngestDocumentWorkflow

STAGES = ["validate_document", "extract_document", "chunk_document", "embed_chunks", "index_chunks"]
INPUT = IngestInput(job_id="j1", tenant_id="t1", document_id="d1", document_version_id="v1")

pytestmark = pytest.mark.integration


async def run(activities: list, finished: list[FinishJobInput]) -> None:
    @activity.defn(name="finish_job")
    async def finish_job(params: FinishJobInput) -> None:
        finished.append(params)

    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="test-ingestion",
            workflows=[IngestDocumentWorkflow],
            activities=[*activities, finish_job],
        ),
    ):
        result = await env.client.execute_workflow(
            IngestDocumentWorkflow.run,
            INPUT,
            id=f"ingest-{uuid.uuid4().hex}",
            task_queue="test-ingestion",
        )
        assert result.document_version_id == "v1"
        assert result.stages_completed == STAGES


async def test_ingest_workflow_runs_all_stages_and_marks_the_job_succeeded() -> None:
    finished: list[FinishJobInput] = []
    await run(ALL_ACTIVITIES, finished)

    assert [(f.job_id, f.status) for f in finished] == [("j1", "succeeded")]


async def test_ingest_workflow_marks_the_job_failed_when_a_stage_fails() -> None:
    @activity.defn(name="extract_document")
    async def broken_extract(params: IngestInput) -> str:
        raise ApplicationError("cannot parse", type="ParseError", non_retryable=True)

    activities = [a for a in ALL_ACTIVITIES if a.__name__ != "extract_document"]
    finished: list[FinishJobInput] = []
    with pytest.raises(WorkflowFailureError):
        await run([*activities, broken_extract], finished)

    assert [(f.status, f.error_code) for f in finished] == [("failed", "ParseError")]
