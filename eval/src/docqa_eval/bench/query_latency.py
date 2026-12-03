"""G3, query performance (Discussion #179): retrieval stays fast alone and under load.

Questions are built from the benchmark corpus's vocabulary, so retrieval does real work. With
the fake LLM, end-to-end time is retrieval plus our own overhead; Prometheus gives retrieval
alone. Records:

- G3.1a / G3.1b retrieval p50 ≤ 100 ms and p95 ≤ 300 ms, one user asking in sequence;
- G3.2a retrieval p95 ≤ 500 ms with ``users`` concurrent users;
- G3.2b error rate < 0.1 % under that load;
- G2.4 retrieval p95 under the same load while ``ingest_docs`` documents ingest ≤ 1.5x G3.2a;
- G3.3 retrieval p95 ≤ 2x the p95 of the latest run on a corpus of at most 20k chunks (recorded
  once such a baseline run exists and this corpus is larger);
- G3.4 retrieval p95 of the seeded user (tenant-wide documents only) ≤ 1.5x that of
  ``broad_user``, who also reads group documents;
- G3.5 our own overhead p95 ≤ 50 ms: client p95 minus retrieval p95 minus model p95 (an upper
  bound, from the one-user phase);
- G3.6 time to first answer text p95 ≤ 600 ms, as the client sees it (fake LLM).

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
from docqa_eval.bench.many_docs import upload_shard
from docqa_eval.bench.prometheus import histogram_ms, retrieval_quantile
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
    ingest_docs: int = 500
    uploaders: int = 4
    broad_user: str = "u_hr_1"
    baseline_max_chunks: int = 20_000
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


def _while_ingesting(
    new_client: Callable[[], BackendClient], run_id: str, config: QueryConfig, seed: int
) -> LoadResult:
    """The load phase again, while ``ingest_docs`` small documents upload and ingest."""

    def ingest() -> None:
        shards = [range(i, config.ingest_docs, config.uploaders) for i in range(config.uploaders)]

        def one(indexes: range) -> None:
            client = new_client()
            try:
                upload_shard(client, f"{run_id}-g24", 1, indexes)
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=config.uploaders) as executor:
            list(executor.map(one, shards))

    uploader = threading.Thread(target=ingest, daemon=True)
    uploader.start()
    time.sleep(5)  # let ingestion get going before measuring
    loaded = concurrent(new_client, config.users, config.load_seconds, seed=seed)
    uploader.join(timeout=1)
    return loaded


def _ratio(value: float | None, base: float | None) -> float | None:
    return round(value / base, 2) if value is not None and base else None


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: QueryConfig,
    user_client: Callable[[str], BackendClient] | None = None,
) -> list[GoalResult]:
    """Run the one-user, load, ingest and access phases; record every goal and return them."""
    corpus = store.corpus_size()
    seed = zlib.crc32((run_id + config.salt).encode())
    alone = sequential(new_client(), questions(config.sequential, seed=seed))
    broad = (
        sequential(user_client(config.broad_user), questions(config.sequential, seed=seed + 7))
        if user_client
        else None
    )

    def server(q: float, phase: LoadResult) -> float | None:
        # Samples are stamped when they reach Prometheus, up to EXPORT_LAG_S after the phase.
        end = phase.ended + EXPORT_LAG_S
        return retrieval_quantile(config.grafana, q, window_s=end - phase.started, at=end)

    alone_details = {**corpus, **_client_ms(alone)}
    time.sleep(EXPORT_LAG_S)  # the alone phase's window must not reach into the load
    loaded = concurrent(new_client, config.users, config.load_seconds, seed=seed + 1)
    time.sleep(EXPORT_LAG_S)
    ingesting = (
        _while_ingesting(new_client, run_id, config, seed + 2) if config.ingest_docs else None
    )
    time.sleep(EXPORT_LAG_S)
    load_details = {**corpus, **_client_ms(loaded), "users": config.users}
    store.samples(
        run_id,
        "query_latency_ms_under_load",
        "ms",
        [(datetime.fromtimestamp(a.started_at, UTC), a.total_s * 1000) for a in loaded.answers],
    )
    error_rate = loaded.errors / len(loaded.answers) * 100 if loaded.answers else None
    alone_p95 = server(0.95, alone)
    loaded_p95 = server(0.95, loaded)
    results = [
        GoalResult(
            "G3.1a", "retrieval p50, one user", server(0.5, alone), "ms", "<=", 100, alone_details
        ),
        GoalResult("G3.1b", "retrieval p95, one user", alone_p95, "ms", "<=", 300, alone_details),
        GoalResult(
            "G3.2a",
            f"retrieval p95, {config.users} users",
            loaded_p95,
            "ms",
            "<=",
            500,
            load_details,
        ),
        GoalResult(
            "G3.2b", f"error rate, {config.users} users", error_rate, "%", "<=", 0.1, load_details
        ),
        *_extra_goals(
            store,
            config,
            _Measured(corpus, alone, alone_p95, loaded_p95, ingesting, broad),
            server,
        ),
    ]
    for result in results:
        store.record(run_id, result)
    return results


@dataclass(frozen=True)
class _Measured:
    """What the phases measured, for the goals beyond G3.1-G3.2."""

    corpus: dict[str, int]
    alone: LoadResult
    alone_p95: float | None
    loaded_p95: float | None
    ingesting: LoadResult | None
    broad: LoadResult | None


def _extra_goals(
    store: ResultsStore,
    config: QueryConfig,
    m: _Measured,
    server: Callable[[float, LoadResult], float | None],
) -> list[GoalResult]:
    """G2.4, G3.3-G3.6."""
    corpus, alone, alone_p95, loaded_p95 = m.corpus, m.alone, m.alone_p95, m.loaded_p95
    ingesting, broad = m.ingesting, m.broad
    results: list[GoalResult] = []
    if ingesting is not None:
        busy_p95 = server(0.95, ingesting)
        results.append(
            GoalResult(
                "G2.4",
                "retrieval p95 during ingest / idle",
                _ratio(busy_p95, loaded_p95),
                "x",
                "<=",
                1.5,
                {"idle_p95_ms": loaded_p95, "ingesting_p95_ms": busy_p95, **_client_ms(ingesting)},
            )
        )
    baseline = store.smallest_corpus_value("G3.1b", max_chunks=config.baseline_max_chunks)
    if baseline is not None and corpus["chunks"] > config.baseline_max_chunks:
        results.append(
            GoalResult(
                "G3.3",
                "retrieval p95 at this corpus / small corpus",
                _ratio(alone_p95, baseline[0]),
                "x",
                "<=",
                2,
                {**corpus, "baseline_p95_ms": baseline[0], "baseline_chunks": baseline[1]},
            )
        )
    if broad is not None:
        broad_p95 = server(0.95, broad)
        results.append(
            GoalResult(
                "G3.4",
                "retrieval p95, restricted / broad user",
                _ratio(alone_p95, broad_p95),
                "x",
                "<=",
                1.5,
                {"restricted_p95_ms": alone_p95, "broad_p95_ms": broad_p95},
            )
        )
    window_s, at = alone.ended - alone.started, alone.ended
    llm_p95 = histogram_ms(
        config.grafana,
        "docqa_llm_duration_seconds",
        0.95,
        window_s=window_s,
        at=at,
        labels='service_name="docqa-ai-api"',
    )
    client_p95 = _client_ms(alone)["client_p95_ms"]
    overhead = (
        round(client_p95 - alone_p95 - llm_p95, 1)
        if alone_p95 is not None and llm_p95 is not None
        else None
    )
    first = [a.first_delta_s * 1000 for a in alone.answers if a.first_delta_s is not None]
    results += [
        GoalResult(
            "G3.5",
            "overhead outside retrieval and model, p95",
            overhead,
            "ms",
            "<=",
            50,
            {"client_p95_ms": client_p95, "retrieval_p95_ms": alone_p95, "llm_p95_ms": llm_p95},
        ),
        GoalResult(
            "G3.6",
            "time to first answer text p95",
            percentile(first, 95),
            "ms",
            "<=",
            600,
            {"questions": len(first)},
        ),
    ]
    return results
