"""Dispatcher: admitted jobs start one workflow each; failures go back to the queue."""

import uuid
from dataclasses import dataclass, field, replace

import pytest
from temporalio.exceptions import WorkflowAlreadyStartedError

from docqa_core.config import DispatcherSettings
from docqa_core.value_sets import JobKind, JobStatus
from docqa_workers.activities.deletes import DeleteInput
from docqa_workers.activities.permissions import SyncInput
from docqa_workers.dispatcher import Dispatcher, workflow_for, workflow_id_for
from docqa_workers.jobs import AdmittedJob, JobTarget

TENANT = uuid.uuid4()


@dataclass
class FakeJobs:
    admitted: list[AdmittedJob] = field(default_factory=list)
    targets: dict[uuid.UUID, JobTarget] = field(default_factory=dict)
    started_calls: list[tuple[uuid.UUID, str, str | None]] = field(default_factory=list)
    requeued: list[uuid.UUID] = field(default_factory=list)
    finished: list[tuple[uuid.UUID, JobStatus, str | None]] = field(default_factory=list)
    admit_args: list[tuple[int, int]] = field(default_factory=list)

    async def admit(self, *, per_tenant: int, global_limit: int) -> list[AdmittedJob]:
        self.admit_args.append((per_tenant, global_limit))
        return self.admitted

    async def target(self, job: AdmittedJob) -> JobTarget | None:
        return self.targets.get(job.job_id)

    async def started(self, job: AdmittedJob, *, workflow_id: str, run_id: str | None) -> None:
        self.started_calls.append((job.job_id, workflow_id, run_id))

    async def requeue(self, job: AdmittedJob) -> None:
        self.requeued.append(job.job_id)

    async def finish(
        self, *, tenant_id, job_id, status, error_code=None, error_message=None
    ) -> None:
        self.finished.append((job_id, status, error_code))


@dataclass
class FakeHandle:
    first_execution_run_id: str = "run-1"


@dataclass
class FakeClient:
    fail_with: BaseException | None = None
    starts: list[tuple[object, str, str]] = field(default_factory=list)

    async def start_workflow(self, _run, params, *, id: str, task_queue: str) -> FakeHandle:  # noqa: A002
        if self.fail_with is not None:
            raise self.fail_with
        self.starts.append((params, id, task_queue))
        return FakeHandle()


def ingest_job(kind: JobKind = JobKind.INGEST) -> tuple[AdmittedJob, JobTarget]:
    job_id = uuid.uuid4()
    target = JobTarget(
        job_id=job_id,
        tenant_id=TENANT,
        kind=kind,
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
    )
    return AdmittedJob(job_id=job_id, tenant_id=TENANT), target


def dispatcher(jobs: FakeJobs, client: FakeClient) -> Dispatcher:
    return Dispatcher(
        jobs=jobs,  # type: ignore[arg-type]
        client=client,  # type: ignore[arg-type]
        task_queue="ingestion",
        settings=DispatcherSettings(per_tenant_running=3, global_running=20),
    )


async def test_dispatcher_starts_one_workflow_per_admitted_job() -> None:
    admitted, target = ingest_job()
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})
    client = FakeClient()

    count = await dispatcher(jobs, client).tick()

    assert count == 1
    assert jobs.admit_args == [(3, 20)]
    (params, workflow_id, queue) = client.starts[0]
    assert workflow_id == workflow_id_for(admitted.job_id) == f"job-{admitted.job_id}"
    assert queue == "ingestion"
    assert params.job_id == str(admitted.job_id)
    assert params.document_version_id == str(target.document_version_id)
    assert jobs.started_calls == [(admitted.job_id, workflow_id, "run-1")]


async def test_dispatcher_treats_an_already_started_workflow_as_started() -> None:
    admitted, target = ingest_job()
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})
    client = FakeClient(fail_with=WorkflowAlreadyStartedError("job", "IngestDocumentWorkflow"))

    await dispatcher(jobs, client).tick()

    assert jobs.started_calls == [(admitted.job_id, workflow_id_for(admitted.job_id), None)]
    assert jobs.requeued == []


async def test_dispatcher_requeues_a_job_whose_workflow_cannot_start() -> None:
    admitted, target = ingest_job()
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})

    await dispatcher(jobs, FakeClient(fail_with=RuntimeError("temporal down"))).tick()

    assert jobs.requeued == [admitted.job_id]
    assert jobs.started_calls == []


async def test_dispatcher_fails_job_kinds_it_has_no_workflow_for() -> None:
    admitted, target = ingest_job(JobKind.PURGE)
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})
    client = FakeClient()

    await dispatcher(jobs, client).tick()

    assert client.starts == []
    assert jobs.finished == [(admitted.job_id, JobStatus.FAILED, "unsupported_job")]


async def test_dispatcher_starts_a_permission_sync_for_the_document() -> None:
    admitted, target = ingest_job(JobKind.PERMISSION_SYNC)
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})
    client = FakeClient()

    await dispatcher(jobs, client).tick()

    (params, workflow_id, _) = client.starts[0]
    assert isinstance(params, SyncInput)
    assert params.document_id == str(target.document_id)
    assert workflow_id == workflow_id_for(admitted.job_id)


async def test_dispatcher_starts_a_delete_for_the_document() -> None:
    admitted, target = ingest_job(JobKind.DELETE)
    jobs = FakeJobs(admitted=[admitted], targets={admitted.job_id: target})
    client = FakeClient()

    await dispatcher(jobs, client).tick()

    (params, _, _) = client.starts[0]
    assert isinstance(params, DeleteInput)
    assert params.document_id == str(target.document_id)


def test_jobs_without_the_links_their_workflow_needs_have_no_workflow() -> None:
    _, target = ingest_job()
    assert workflow_for(replace(target, document_version_id=None)) is None
    assert workflow_for(replace(target, kind=JobKind.PERMISSION_SYNC, document_id=None)) is None


async def test_dispatcher_skips_a_job_whose_row_is_gone() -> None:
    admitted, _ = ingest_job()
    client = FakeClient()

    assert await dispatcher(FakeJobs(admitted=[admitted]), client).tick() == 1
    assert client.starts == []


@pytest.mark.parametrize("admitted", [[]])
async def test_dispatcher_does_nothing_when_nothing_is_admitted(admitted) -> None:
    client = FakeClient()
    assert await dispatcher(FakeJobs(admitted=admitted), client).tick() == 0
    assert client.starts == []
