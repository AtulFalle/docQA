"""G2, many documents (Discussion #179): bulk ingestion throughput and corpus growth.

Uploads ``count`` small text documents from ``uploaders`` parallel clients, waits until every
ingest job has ended, and records:

- G2.2 documents per minute from the first upload to the last finished job, ≥ 1000 (meaningful
  with the fake embedder; with a real one it is reported);
- G2.2b failed ingests = 0;
- G2.1 chunks in the index after the run ≥ 500,000 (the must; 1,000,000 is the stretch), so it
  passes once repeated runs have grown the corpus that far;
- G2.1a peak memory of the whole stack ≤ ``memory_limit_gib`` (11 GB on the test bed), and
  G2.1c containers OOM-killed = 0;
- G1.4 the embedder's share of ingest time (reported; per stage in the details), and G6.6b the
  share spent screening chunks for injection (L3) ≤ 10 %. Both from the worker's
  ``docqa.ingest.stage.duration`` in Prometheus.

Each run adds to the corpus; run it repeatedly to grow the index to the sizes G3.3 compares
(10k, 100k, 500k chunks). The corpus size after the run is in the details.
"""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from docqa_eval.bench.client import BackendClient
from docqa_eval.bench.corpus import make_text
from docqa_eval.bench.prometheus import increase
from docqa_eval.bench.results import GoalResult, ResultsStore
from docqa_eval.bench.stack_memory import StackSampler, oom_killed

MIN_DOCS_PER_MINUTE = 1000.0
MIN_CHUNKS = 500_000
STAGES = ("extract", "chunk", "screen", "embed", "store")
EXPORT_LAG_S = 60
# Bench tenant only: lifts the per-tenant product defaults out of the way of a scale run.
BENCH_LIMITS = {
    "max_documents": 1_000_000,
    "max_concurrent_uploads_per_user": 64,
    "max_concurrent_uploads": 256,
    "max_queued_jobs": 1_000_000,
    "max_storage_bytes": 500 * 1024**3,
}


@dataclass(frozen=True)
class ManyDocsConfig:
    """How many documents, how big, how many parallel uploaders, how long to wait."""

    count: int = 1000
    pages: int = 5
    uploaders: int = 8
    timeout_s: float = 3600.0
    dev_user: str = "u_eng_1"
    grafana: str = "http://localhost:3002"
    memory_limit_gib: float = 11.0


def upload_shard(client: BackendClient, run_id: str, pages: int, indexes: range) -> list[str]:
    """Upload one small text document per index; return the ingest job ids."""
    jobs = []
    for index in indexes:
        content = make_text(pages, seed=index, tag=f"{run_id}-{index}")
        jobs.append(
            client.upload(f"bench-{run_id[:8]}-{index}.txt", content, mime="text/plain").job_id
        )
    return jobs


def wait_all(client: BackendClient, jobs: list[str], timeout_s: float) -> list[str]:
    """Wait for every job to end; return their final statuses."""
    return [client.wait_for_job(job, timeout_s=timeout_s).status for job in jobs]


def _upload_and_wait(
    new_client: Callable[[], BackendClient], run_id: str, config: ManyDocsConfig, indexes: range
) -> list[str]:
    client = new_client()
    statuses = wait_all(
        client, upload_shard(client, run_id, config.pages, indexes), config.timeout_s
    )
    client.close()
    return statuses


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: ManyDocsConfig,
) -> list[GoalResult]:
    """Upload and ingest ``config.count`` documents; record and return the G2 results."""
    tenant = store.raise_tenant_limits(config.dev_user, BENCH_LIMITS)
    shards = [range(i, config.count, config.uploaders) for i in range(config.uploaders)]
    started = time.monotonic()
    wall_started = time.time()
    with StackSampler() as memory, ThreadPoolExecutor(max_workers=config.uploaders) as executor:
        statuses = [
            s
            for shard in executor.map(
                lambda r: _upload_and_wait(new_client, run_id, config, r), shards
            )
            for s in shard
        ]
    minutes = (time.monotonic() - started) / 60
    wall_ended = time.time()
    failed = sum(1 for s in statuses if s != "succeeded")
    details = {
        **store.corpus_size(),
        "uploaded": config.count,
        "pages_each": config.pages,
        "uploaders": config.uploaders,
        "minutes": round(minutes, 2),
        "tenant": tenant,
        "bench_limits": BENCH_LIMITS,
    }
    results = [
        GoalResult(
            "G2.2",
            "bulk ingestion throughput",
            round(config.count / max(minutes, 1e-6), 1),
            "docs/min",
            ">=",
            MIN_DOCS_PER_MINUTE,
            details,
        ),
        GoalResult(
            "G2.2b", "failed ingests in the bulk run", float(failed), "docs", "==", 0, details
        ),
    ]
    results += _scale_goals(config, details, memory)
    time.sleep(EXPORT_LAG_S)
    results += _stage_goals(config.grafana, wall_started, wall_ended)
    for result in results:
        store.record(run_id, result)
    return results


def _scale_goals(
    config: ManyDocsConfig, details: dict[str, Any], memory: StackSampler
) -> list[GoalResult]:
    killed = oom_killed()
    return [
        GoalResult(
            "G2.1",
            "chunks in the index",
            float(details["chunks"]),
            "chunks",
            ">=",
            MIN_CHUNKS,
            details,
        ),
        GoalResult(
            "G2.1a",
            "peak memory of the whole stack",
            memory.peak_gib,
            "GiB",
            "<=",
            config.memory_limit_gib,
            {"chunks": details["chunks"]},
        ),
        GoalResult(
            "G2.1c", "containers OOM-killed", len(killed), "", "==", 0, {"containers": killed}
        ),
    ]


def _stage_goals(grafana: str, started: float, ended: float) -> list[GoalResult]:
    seconds = {
        stage: increase(
            grafana,
            f'docqa_ingest_stage_duration_seconds_sum{{stage="{stage}"}}',
            window_s=ended - started + EXPORT_LAG_S,
            at=ended + EXPORT_LAG_S,
        )
        for stage in STAGES
    }
    total = sum(seconds.values())

    def share(stage: str) -> float | None:
        return round(seconds[stage] / total * 100, 1) if total else None

    stage_details = {"stage_seconds": {k: round(v, 2) for k, v in seconds.items()}}
    return [
        GoalResult(
            "G1.4", "embedder share of ingest time", share("embed"), "%", "<=", 100, stage_details
        ),
        GoalResult(
            "G6.6b",
            "injection screening share of ingest time",
            share("screen"),
            "%",
            "<=",
            10,
            stage_details,
        ),
    ]
