"""Ingest workflow against Temporal's test server, with recording activities."""

import uuid
from dataclasses import dataclass, field

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from docqa_core.domain import Heading
from docqa_workers.activities.ingest import (
    REJECTED,
    BatchInput,
    BatchResult,
    FinalizeInput,
    IngestInput,
    OutcomeInput,
    Prepared,
)
from docqa_workers.activities.jobs import FinishJobInput
from docqa_workers.workflows.ingest import IngestDocumentWorkflow

INPUT = IngestInput(job_id="j1", tenant_id="t1", document_id="d1", document_version_id="v1")

pytestmark = pytest.mark.integration


@dataclass
class Recorder:
    """Stands in for the worker's activities and records what the workflow asked for."""

    pages: int = 120
    reject_batch_from: int | None = None
    fail_batch_from: int | None = None
    batches: list[tuple[int, int, int, list[Heading]]] = field(default_factory=list)
    finalized: list[int] = field(default_factory=list)
    outcomes: list[OutcomeInput] = field(default_factory=list)
    finished: list[FinishJobInput] = field(default_factory=list)

    def activities(self) -> list:
        @activity.defn(name="prepare_version")
        async def prepare(params: IngestInput) -> Prepared:
            return Prepared("raw/t1/v1", "application/pdf", self.pages, 50)

        @activity.defn(name="index_batch")
        async def index_batch(batch: BatchInput) -> BatchResult:
            self.batches.append(
                (batch.first_page, batch.last_page, batch.first_ordinal, batch.headings)
            )
            if self.reject_batch_from and batch.first_page >= self.reject_batch_from:
                raise ApplicationError(
                    "more than 100 chunks", "too_many_chunks", type=REJECTED, non_retryable=True
                )
            if self.fail_batch_from and batch.first_page >= self.fail_batch_from:
                raise ApplicationError(
                    "embedder down", type="ProviderUnavailable", non_retryable=True
                )
            pages = batch.last_page - batch.first_page + 1
            return BatchResult(
                next_ordinal=batch.first_ordinal + pages,
                headings=[Heading(1, f"Part {batch.last_page}")],
            )

        @activity.defn(name="finalize_version")
        async def finalize(final: FinalizeInput) -> None:
            self.finalized.append(final.chunk_count)

        @activity.defn(name="record_outcome")
        async def record(outcome: OutcomeInput) -> None:
            self.outcomes.append(outcome)

        @activity.defn(name="finish_job")
        async def finish(params: FinishJobInput) -> None:
            self.finished.append(params)

        return [prepare, index_batch, finalize, record, finish]


async def run(recorder: Recorder) -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="test-ingestion",
            workflows=[IngestDocumentWorkflow],
            activities=recorder.activities(),
        ),
    ):
        await env.client.execute_workflow(
            IngestDocumentWorkflow.run,
            INPUT,
            id=f"ingest-{uuid.uuid4().hex}",
            task_queue="test-ingestion",
        )


async def test_ingest_reads_pages_in_batches_carrying_ordinals_and_headings() -> None:
    recorder = Recorder(pages=120)

    await run(recorder)

    assert [(b[0], b[1], b[2]) for b in recorder.batches] == [
        (1, 50, 0),
        (51, 100, 50),
        (101, 120, 100),
    ]
    assert recorder.batches[1][3] == [Heading(1, "Part 50")]
    assert recorder.finalized == [120]
    assert recorder.outcomes == []
    assert [(f.job_id, f.status) for f in recorder.finished] == [("j1", "succeeded")]


async def test_a_rejection_marks_the_version_rejected_and_the_job_failed() -> None:
    recorder = Recorder(pages=120, reject_batch_from=51)

    with pytest.raises(WorkflowFailureError):
        await run(recorder)

    assert len(recorder.batches) == 2  # never retried
    assert recorder.finalized == []
    (outcome,) = recorder.outcomes
    assert (outcome.rejection_reason, outcome.error_code) == ("too_many_chunks", "too_many_chunks")
    assert [(f.status, f.error_code) for f in recorder.finished] == [("failed", "too_many_chunks")]


async def test_any_other_failure_marks_the_version_failed() -> None:
    recorder = Recorder(pages=10, fail_batch_from=1)

    with pytest.raises(WorkflowFailureError):
        await run(recorder)

    (outcome,) = recorder.outcomes
    assert outcome.rejection_reason is None
    assert outcome.error_code == "ProviderUnavailable"
    assert [(f.status, f.error_code) for f in recorder.finished] == [
        ("failed", "ProviderUnavailable")
    ]
