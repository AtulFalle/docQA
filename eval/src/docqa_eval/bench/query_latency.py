"""G3, query performance (Discussion #179): retrieval stays fast alone and under load.

Questions are built from the benchmark corpus's vocabulary, so retrieval does real work. With
the fake LLM, end-to-end time is retrieval plus our own overhead; Prometheus gives retrieval
alone. Records:

- G3.1a / G3.1b retrieval p50 ≤ 100 ms and p95 ≤ 300 ms, one user asking in sequence;
- G3.2a retrieval p95 ≤ 500 ms with ``users`` concurrent users;
- G3.2b error rate < 0.1 % under that load.

The corpus size at the time of the run is stored in the details, so runs at 10k, 100k and
500k chunks line up on the Goal board's corpus-size panel (G3.3).

Question seeds come from the run id, so each run starts with a cold answer cache (G4) and
retrieval is measured; each load user still repeats its own pool, which exercises the cache.
"""

import random
import statistics
import threading
import time
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from docqa_eval.bench.client import Answer, BackendClient
from docqa_eval.bench.corpus import WORDS
from docqa_eval.bench.prometheus import retrieval_quantile
from docqa_eval.bench.results import GoalResult, ResultsStore

HTTP_OK = 200
# Metrics reach Prometheus after the 10 s OTLP export and the collector's flush.
EXPORT_LAG_S = 30.0
_TEMPLATES = (
    "What does the {a} say about {b}?",
    "How is {a} {b} handled in the {c} section?",
    "Summarise the rules for {a} and {b}.",
    "When does {a} apply to {b} {c}?",
)


def questions(count: int, *, seed: int = 11) -> list[str]:
    """``count`` questions over the corpus vocabulary (deterministic)."""
    rng = random.Random(seed)  # noqa: S311 - synthetic text
    return [
        rng.choice(_TEMPLATES).format(a=rng.choice(WORDS), b=rng.choice(WORDS), c=rng.choice(WORDS))
        for _ in range(count)
    ]


def percentile(values: list[float], p: float) -> float | None:
    """The ``p``-th percentile (0-100), or None for no values."""
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(p) - 1]


@dataclass(frozen=True)
class QueryConfig:
    """How many questions alone, how many users for how long under load."""

    sequential: int = 200
    users: int = 50
    load_seconds: float = 60.0
    grafana: str = "http://localhost:3002"
    salt: str = ""
    """Added to the run id to seed the questions: a repeat in one run starts with a cold cache."""


@dataclass(frozen=True)
class LoadResult:
    """What a load phase measured on the client side."""

    answers: list[Answer]
    started: float
    ended: float

    @property
    def errors(self) -> int:
        """Application errors: the backend answered, but not 200 with a ``done`` event."""
        return sum(1 for a in self.answers if a.status and (a.status != HTTP_OK or not a.done))

    @property
    def transport_errors(self) -> int:
        """Requests that never got an HTTP response (status 0).

        Connection resets on the test bed's network path (Docker Desktop port forwarding):
        reported in the details, not counted as application errors.
        """
        return sum(1 for a in self.answers if not a.status)


def sequential(client: BackendClient, asked: list[str]) -> LoadResult:
    """One user, one question after another."""
    started = time.time()
    answers = [client.ask(question) for question in asked]
    return LoadResult(answers, started, time.time())


def concurrent(
    new_client: Callable[[], BackendClient], users: int, seconds: float, *, seed: int = 100
) -> LoadResult:
    """``users`` threads, each asking its own pool of questions in a loop for ``seconds``."""
    answers: list[Answer] = []
    lock = threading.Lock()
    deadline = time.monotonic() + seconds

    def user(index: int) -> None:
        client = new_client()
        pool = questions(50, seed=seed + index)
        i = 0
        while time.monotonic() < deadline:
            answer = client.ask(pool[i % len(pool)])
            with lock:
                answers.append(answer)
            i += 1
        client.close()

    started = time.time()
    with ThreadPoolExecutor(max_workers=users) as executor:
        list(executor.map(user, range(users)))
    return LoadResult(answers, started, time.time())


def _client_ms(result: LoadResult) -> dict[str, Any]:
    ok = [a.total_s * 1000 for a in result.answers if a.status == HTTP_OK and a.done]
    return {
        "questions": len(result.answers),
        "client_p50_ms": round(percentile(ok, 50) or 0, 1),
        "client_p95_ms": round(percentile(ok, 95) or 0, 1),
        "throughput_qps": round(len(result.answers) / max(result.ended - result.started, 1e-6), 1),
        "app_errors": result.errors,
        "transport_errors": result.transport_errors,
    }


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: QueryConfig,
) -> list[GoalResult]:
    """Run G3.1 alone, then G3.2 under load; record every goal and return the results."""
    corpus = store.corpus_size()
    seed = zlib.crc32((run_id + config.salt).encode())
    alone = sequential(new_client(), questions(config.sequential, seed=seed))

    def server(q: float, phase: LoadResult) -> float | None:
        # Samples are stamped when they reach Prometheus, up to EXPORT_LAG_S after the phase.
        end = phase.ended + EXPORT_LAG_S
        return retrieval_quantile(config.grafana, q, window_s=end - phase.started, at=end)

    alone_details = {**corpus, **_client_ms(alone)}
    time.sleep(EXPORT_LAG_S)  # the alone phase's window must not reach into the load
    loaded = concurrent(new_client, config.users, config.load_seconds, seed=seed + 1)
    time.sleep(EXPORT_LAG_S)
    load_details = {**corpus, **_client_ms(loaded), "users": config.users}
    store.samples(
        run_id,
        "query_latency_ms_under_load",
        "ms",
        [(datetime.fromtimestamp(a.started_at, UTC), a.total_s * 1000) for a in loaded.answers],
    )
    error_rate = loaded.errors / len(loaded.answers) * 100 if loaded.answers else None
    results = [
        GoalResult(
            "G3.1a", "retrieval p50, one user", server(0.5, alone), "ms", "<=", 100, alone_details
        ),
        GoalResult(
            "G3.1b", "retrieval p95, one user", server(0.95, alone), "ms", "<=", 300, alone_details
        ),
        GoalResult(
            "G3.2a",
            f"retrieval p95, {config.users} users",
            server(0.95, loaded),
            "ms",
            "<=",
            500,
            load_details,
        ),
        GoalResult(
            "G3.2b", f"error rate, {config.users} users", error_rate, "%", "<=", 0.1, load_details
        ),
    ]
    for result in results:
        store.record(run_id, result)
    return results
