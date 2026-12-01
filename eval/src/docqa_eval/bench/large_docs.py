"""G1, large documents (Discussion #179): a huge PDF ingests with flat memory and good speed.

Uploads a small PDF and a large one, one after the other, while sampling the worker's memory,
and records:

- G1.1 the large document ingested (1 = yes);
- G1.2a the worker's peak total memory during it (process + file cache, what counts towards
  the container limit), ≤ 1024 MiB;
- G1.2b peak process (anon) memory for the large document ÷ for the small one, ≤ 1.2: memory
  does not grow with page count;
- G1.3 pages per minute from upload completion to job success, ≥ 2000 (meaningful with the
  fake embedder; with a real one it is reported, and the embedder's share shows on Grafana).
"""

import time
from collections.abc import Callable
from dataclasses import dataclass

from docqa_eval.bench.client import BackendClient, BenchError
from docqa_eval.bench.corpus import make_pdf
from docqa_eval.bench.results import GoalResult, ResultsStore
from docqa_eval.bench.sampler import MemorySampler

PDF = "application/pdf"
MAX_PEAK_MIB = 1024.0
MAX_GROWTH = 1.2
MIN_PAGES_PER_MINUTE = 2000.0


@dataclass(frozen=True)
class Ingested:
    """One document's ingestion, as the bench measured it."""

    pages: int
    status: str
    seconds: float
    peak_anon_mib: float
    peak_total_mib: float

    @property
    def pages_per_minute(self) -> float:
        """Throughput over the whole ingest."""
        return self.pages / self.seconds * 60 if self.seconds > 0 else 0.0


def ingest_one(  # noqa: PLR0913 - keyword-only settings of one ingest
    client: BackendClient,
    store: ResultsStore,
    run_id: str,
    *,
    role: str,
    pages: int,
    sampler: Callable[[], MemorySampler],
    timeout_s: float,
) -> Ingested:
    """Upload a ``pages``-page PDF and wait for its ingest while sampling worker memory."""
    content = make_pdf(pages, tag=f"{run_id}-{pages}")
    with sampler() as memory:
        upload = client.upload(f"bench-{pages}p-{run_id[:8]}.pdf", content, mime=PDF)
        started = time.monotonic()
        outcome = client.wait_for_job(upload.job_id, timeout_s=timeout_s)
    for kind in ("anon", "total"):
        store.samples(
            run_id,
            f"worker_memory_{kind}_{role}",
            "MiB",
            [(s.at, s.anon_mib if kind == "anon" else s.total_mib) for s in memory.samples],
        )
    return Ingested(
        pages=pages,
        status=outcome.status,
        seconds=outcome.finished_monotonic - started,
        peak_anon_mib=memory.peak_anon_mib,
        peak_total_mib=memory.peak_total_mib,
    )


def goals(small: Ingested, large: Ingested) -> list[GoalResult]:
    """The G1 results for one small and one large ingestion."""
    detail = {
        "pages": large.pages,
        "seconds": round(large.seconds, 1),
        "small_pages": small.pages,
        "small_peak_anon_mib": round(small.peak_anon_mib, 1),
        "large_peak_anon_mib": round(large.peak_anon_mib, 1),
    }
    succeeded = large.status == "succeeded"
    growth = large.peak_anon_mib / small.peak_anon_mib if small.peak_anon_mib > 0 else None
    return [
        GoalResult(
            "G1.1",
            f"{large.pages}-page PDF ingested",
            1.0 if succeeded else 0.0,
            "bool",
            "==",
            1.0,
            {**detail, "status": large.status},
        ),
        GoalResult(
            "G1.2a",
            "worker peak memory (process + file cache), large document",
            round(large.peak_total_mib, 1) or None,
            "MiB",
            "<=",
            MAX_PEAK_MIB,
            detail,
        ),
        GoalResult(
            "G1.2b",
            "peak process memory, large ÷ small document",
            round(growth, 3) if growth is not None else None,
            "ratio",
            "<=",
            MAX_GROWTH,
            detail,
        ),
        GoalResult(
            "G1.3",
            "ingestion throughput, large document",
            round(large.pages_per_minute, 1) if succeeded else None,
            "pages/min",
            ">=",
            MIN_PAGES_PER_MINUTE,
            detail,
        ),
    ]


@dataclass(frozen=True)
class LargeDocsConfig:
    """How big the two documents are, which container is the worker, how long to wait."""

    small_pages: int = 100
    large_pages: int = 5000
    worker_container: str = "docqa-worker-1"
    timeout_s: float = 3600.0


def run(
    client: BackendClient, store: ResultsStore, run_id: str, config: LargeDocsConfig
) -> list[GoalResult]:
    """Run the G1 scenario, record every goal and return the results."""

    def sampler() -> MemorySampler:
        return MemorySampler(config.worker_container)

    def ingest(role: str, pages: int) -> Ingested:
        return ingest_one(
            client,
            store,
            run_id,
            role=role,
            pages=pages,
            sampler=sampler,
            timeout_s=config.timeout_s,
        )

    small = ingest("small", config.small_pages)
    if small.status != "succeeded":
        raise BenchError(f"the {config.small_pages}-page warm-up document ended {small.status}")
    large = ingest("large", config.large_pages)
    results = goals(small, large)
    for result in results:
        store.record(run_id, result)
    return results
