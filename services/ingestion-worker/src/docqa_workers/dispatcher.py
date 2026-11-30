"""Admits queued jobs fairly between tenants and starts their Temporal workflows (ADR 0006 6D).

The backend only inserts a queued ``jobs`` row; it never starts workflows itself, so a burst
from one tenant cannot starve the others. Each tick claims jobs with ``admit_jobs()`` and
starts one workflow per job, with the job id in the workflow id so a retry cannot start it
twice. A job whose workflow cannot start goes back to the queue.
"""

import asyncio
import contextlib
import uuid

from opentelemetry import metrics
from temporalio.client import Client
from temporalio.exceptions import WorkflowAlreadyStartedError

from docqa_core.config import DispatcherSettings
from docqa_core.logging import get_logger
from docqa_core.value_sets import JobKind, JobStatus
from docqa_workers.activities.ingest import IngestInput
from docqa_workers.jobs import AdmittedJob, JobStore
from docqa_workers.workflows.ingest import IngestDocumentWorkflow

log = get_logger(__name__)
_meter = metrics.get_meter("docqa.worker")
_admitted = _meter.create_counter(
    "docqa.jobs.admitted", unit="{job}", description="Jobs admitted by the dispatcher, by kind."
)
_start_failures = _meter.create_counter(
    "docqa.jobs.start_failed", unit="{job}", description="Workflows that could not start."
)


def workflow_id_for(job_id: uuid.UUID) -> str:
    """The Temporal workflow id for a job; one job never runs two workflows."""
    return f"job-{job_id}"


class Dispatcher:
    """Polls ``admit_jobs()`` and starts a workflow for each admitted job."""

    def __init__(
        self,
        *,
        jobs: JobStore,
        client: Client,
        task_queue: str,
        settings: DispatcherSettings,
    ) -> None:
        """Wire the job store, Temporal client and limits."""
        self._jobs = jobs
        self._client = client
        self._task_queue = task_queue
        self._settings = settings

    async def run_forever(self) -> None:
        """Tick until cancelled. A failed tick is logged and retried on the next one."""
        log.info(
            "dispatcher.started",
            per_tenant=self._settings.per_tenant_running,
            global_running=self._settings.global_running,
        )
        while True:
            try:
                await self.tick()
            except Exception:  # keep dispatching; the error is logged
                log.exception("dispatcher.tick_failed")
            await asyncio.sleep(self._settings.poll_interval_s)

    async def tick(self) -> int:
        """Admit what fits and start each job's workflow. Returns how many were admitted."""
        admitted = await self._jobs.admit(
            per_tenant=self._settings.per_tenant_running,
            global_limit=self._settings.global_running,
        )
        for job in admitted:
            await self._start(job)
        return len(admitted)

    async def _start(self, job: AdmittedJob) -> None:
        target = await self._jobs.target(job)
        if target is None:
            return
        if target.kind is not JobKind.INGEST or target.document_version_id is None:
            await self._jobs.finish(
                tenant_id=job.tenant_id,
                job_id=job.job_id,
                status=JobStatus.FAILED,
                error_code="unsupported_job",
                error_message=f"no workflow for {target.kind.value} jobs yet",
            )
            return
        params = IngestInput(
            job_id=str(job.job_id),
            tenant_id=str(job.tenant_id),
            document_id=str(target.document_id),
            document_version_id=str(target.document_version_id),
        )
        workflow_id = workflow_id_for(job.job_id)
        try:
            handle = await self._client.start_workflow(
                IngestDocumentWorkflow.run, params, id=workflow_id, task_queue=self._task_queue
            )
        except WorkflowAlreadyStartedError:
            await self._jobs.started(job, workflow_id=workflow_id, run_id=None)
            return
        except Exception:
            _start_failures.add(1)
            log.exception("dispatcher.start_failed", job_id=str(job.job_id))
            with contextlib.suppress(Exception):  # the next tick re-admits it either way
                await self._jobs.requeue(job)
            return
        await self._jobs.started(job, workflow_id=workflow_id, run_id=handle.first_execution_run_id)
        _admitted.add(1, {"kind": target.kind.value})
        log.info("dispatcher.job_started", job_id=str(job.job_id), workflow_id=workflow_id)
