"""Temporal worker entrypoint."""

import asyncio
import contextlib
from collections.abc import Callable

from temporalio.client import Client, Interceptor
from temporalio.worker import Worker

from docqa_core.config import Settings, get_settings
from docqa_core.db.session import make_engine, make_sessionmaker
from docqa_core.logging import configure_logging, get_logger
from docqa_core.telemetry import setup_telemetry, shutdown_telemetry
from docqa_workers.activities.ingest import IngestActivities
from docqa_workers.activities.jobs import JobActivities
from docqa_workers.container import build_index_activities, build_ingest_activities
from docqa_workers.dispatcher import Dispatcher
from docqa_workers.jobs import JobStore
from docqa_workers.log_context import LogContextInterceptor
from docqa_workers.workflows.deletes import DeleteDocumentWorkflow
from docqa_workers.workflows.ingest import IngestDocumentWorkflow
from docqa_workers.workflows.permissions import PermissionSyncWorkflow


async def run_worker(settings: Settings) -> None:
    """Connect to Temporal and run the ingestion worker (and the dispatcher) until cancelled."""
    interceptors: list[Interceptor] = []
    if settings.otel_enabled:
        from temporalio.contrib.opentelemetry import TracingInterceptor

        interceptors.append(TracingInterceptor())
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        interceptors=interceptors,
    )
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    jobs = JobStore(sessions)
    ingest = build_ingest_activities(settings, sessions)
    index = build_index_activities(settings, sessions)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[IngestDocumentWorkflow, PermissionSyncWorkflow, DeleteDocumentWorkflow],
        activities=[
            *_ingest_steps(ingest),
            index.permissions.sync_permissions,
            index.deletes.delete_document_vectors,
            JobActivities(jobs).finish_job,
        ],
        interceptors=[LogContextInterceptor()],
    )
    get_logger(__name__).info(
        "worker.started",
        task_queue=settings.temporal_task_queue,
        address=settings.temporal_address,
    )
    try:
        async with asyncio.TaskGroup() as tasks:
            _ = tasks.create_task(worker.run())
            if settings.dispatcher.enabled:
                dispatcher = Dispatcher(
                    jobs=jobs,
                    client=client,
                    task_queue=settings.temporal_task_queue,
                    settings=settings.dispatcher,
                )
                _ = tasks.create_task(dispatcher.run_forever())
    finally:
        await ingest.aclose()
        await index.aclose()
        await engine.dispose()


def _ingest_steps(ingest: IngestActivities) -> list[Callable[..., object]]:
    return [
        ingest.prepare_version,
        ingest.index_batch,
        ingest.finalize_version,
        ingest.record_outcome,
    ]


def main() -> None:
    """Configure logging/telemetry and run the worker."""
    settings = get_settings()
    service = f"{settings.service_name}-worker"
    configure_logging(
        settings.log_level, json=settings.log_json, service=service, environment=settings.env
    )
    setup_telemetry(
        service,
        enabled=settings.otel_enabled,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        environment=settings.env,
    )
    try:
        # Ctrl+C is the normal way to stop the worker locally; exit cleanly, no traceback.
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(run_worker(settings))
    finally:
        shutdown_telemetry()
