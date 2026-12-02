"""G2.3, tenant fairness (Discussion #179): one tenant's backlog must not starve another tenant.

Tenant A (the seeded dev user's tenant) uploads a backlog of small text documents. Once every
backlog upload is in, tenant B (a second tenant this scenario creates as bench setup) uploads
one document, and the scenario records:

- G2.3 seconds from B's upload completing to B's ingest job finishing, ≤ 30.

It then waits for A's backlog to drain so the next run starts on an idle stack.
"""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from docqa_eval.bench.client import BackendClient
from docqa_eval.bench.corpus import make_text
from docqa_eval.bench.many_docs import BENCH_LIMITS, upload_shard, wait_all
from docqa_eval.bench.results import GoalResult, ResultsStore

MAX_WAIT_S = 30.0
OTHER_TENANT = "bench-tenant-b"
OTHER_USER = "u_bench_b"


@dataclass(frozen=True)
class FairnessConfig:
    """Tenant A's backlog size and upload parallelism, and who uploads for each tenant."""

    backlog: int = 2000
    pages: int = 1
    uploaders: int = 8
    timeout_s: float = 3600.0
    dev_user: str = "u_eng_1"


def _parallel[T](uploaders: int, work: Callable[[int], list[T]]) -> list[T]:
    with ThreadPoolExecutor(max_workers=uploaders) as executor:
        return [item for shard in executor.map(work, range(uploaders)) for item in shard]


def run(
    client_as: Callable[[str], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: FairnessConfig,
) -> list[GoalResult]:
    """Queue tenant A's backlog, time tenant B's one document; record and return G2.3."""
    tenant_a = store.raise_tenant_limits(config.dev_user, BENCH_LIMITS)
    tenant_b = store.ensure_dev_tenant(OTHER_TENANT, OTHER_USER)

    def upload(shard: int) -> list[str]:
        client = client_as(config.dev_user)
        indexes = range(shard, config.backlog, config.uploaders)
        try:
            return upload_shard(client, run_id, config.pages, indexes)
        finally:
            client.close()

    backlog = _parallel(config.uploaders, upload)
    other = client_as(OTHER_USER)
    try:
        content = make_text(config.pages, seed=config.backlog, tag=f"{run_id}-tenant-b")
        job = other.upload(f"bench-{run_id[:8]}-b.txt", content, mime="text/plain").job_id
        uploaded = time.monotonic()
        queued_ahead = store.unfinished_jobs(tenant_a)
        outcome = other.wait_for_job(job, timeout_s=config.timeout_s)
    finally:
        other.close()

    def drain(shard: int) -> list[str]:
        client = client_as(config.dev_user)
        try:
            return wait_all(client, backlog[shard :: config.uploaders], config.timeout_s)
        finally:
            client.close()

    statuses = _parallel(config.uploaders, drain)
    waited = outcome.finished_monotonic - uploaded
    details = {
        "backlog": config.backlog,
        "tenant_a_unfinished_at_b_upload": queued_ahead,
        "tenant_a_failed": sum(1 for s in statuses if s != "succeeded"),
        "tenant_b_status": outcome.status,
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
    }
    result = GoalResult(
        "G2.3",
        "other tenant's job while one tenant has a backlog",
        round(waited, 1) if outcome.status == "succeeded" else None,
        "s",
        "<=",
        MAX_WAIT_S,
        details,
    )
    store.record(run_id, result)
    return [result]
