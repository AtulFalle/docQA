"""G4, caching (Discussion #179): repeats are fast, the cache is used, and it never leaks.

Needs the stack with ``DOCQA_CACHE__ENABLED=true`` (the compose default) and ``make seed``. The
questions come from the run id, so every run starts cold. Records:

- G4.1 repeated question, same user: client p95 ≤ 30 ms end to end (answer-cache hit);
- G4.2 the same questions from a user with other access: the answer cache misses, the
  query-embedding cache hits; hit rate ≥ 95 % (retrieval p95 cold vs warm in the details);
- G4.3 a replay with 30 % repeats: answer-cache hit rate ≥ 25 %;
- G4.4 wrong or leaked answers = 0: a private document's fact is never answered to another
  user, and never again after the document is deleted.
"""

import random
import time
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from docqa_eval.bench.client import Answer, BackendClient
from docqa_eval.bench.prometheus import increase, retrieval_quantile
from docqa_eval.bench.query_latency import HTTP_OK, percentile, questions
from docqa_eval.bench.results import GoalResult, ResultsStore

# Metrics reach Prometheus late: 10 s OTLP export, then the scrape.
EXPORT_LAG_S = 60
_LOOKUPS = (
    'docqa_cache_lookups_total{{service_name="docqa-ai-api",cache="{cache}",result="{result}"}}'
)


@dataclass(frozen=True)
class CacheConfig:
    """Question counts, the two users, and where Grafana is."""

    questions: int = 50
    replay: int = 200
    repeat_share: float = 0.3
    user: str = "u_eng_1"
    other_user: str = "u_hr_1"
    grafana: str = "http://localhost:3002"
    timeout_s: float = 600.0


def _ok_ms(answers: list[Answer]) -> list[float]:
    return [a.total_s * 1000 for a in answers if a.status == HTTP_OK and a.done]


def _hit_rate(grafana: str, cache: str, *, started: float, ended: float) -> float | None:
    window_s = ended - started
    hits = increase(
        grafana, _LOOKUPS.format(cache=cache, result="hit"), window_s=window_s, at=ended
    )
    misses = increase(
        grafana, _LOOKUPS.format(cache=cache, result="miss"), window_s=window_s, at=ended
    )
    total = hits + misses
    return round(hits / total * 100, 1) if total else None


def replay_workload(count: int, repeat_share: float, *, seed: int) -> list[str]:
    """``count`` questions where about ``repeat_share`` repeat an earlier one."""
    rng = random.Random(seed)  # noqa: S311 - synthetic workload
    fresh = iter(questions(count, seed=seed))
    asked: list[str] = []
    for _ in range(count):
        asked.append(rng.choice(asked) if asked and rng.random() < repeat_share else next(fresh))
    return asked


def _leaks(
    user: BackendClient, other: BackendClient, run_id: str, timeout_s: float
) -> dict[str, Any]:
    """Private fact: answered to its owner, never to another user, never after delete."""
    tag = f"bench{run_id[:8]}"
    code = uuid.uuid4().hex[:10]
    fact = f"The {tag} access code is {code}. Only the {tag} team may use the {tag} access code."
    upload = user.upload(
        f"{tag}-private.txt", fact.encode(), mime="text/plain", visibility="private"
    )
    user.wait_for_job(upload.job_id, timeout_s=timeout_s)
    question = f"What is the {tag} access code?"

    def leaked(answer: Answer) -> bool:
        return upload.document_id in answer.cited or code in answer.text

    owner = user.ask(question)
    foreign = other.ask(question)
    user.delete(upload.document_id)
    time.sleep(2)
    after_delete = user.ask(question)
    return {
        "owner_sees_fact": leaked(owner),
        "other_user_leak": leaked(foreign),
        "after_delete_leak": leaked(after_delete),
        "violations": int(leaked(foreign)) + int(leaked(after_delete)),
    }


def run(
    new_client: Callable[[str], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: CacheConfig,
) -> list[GoalResult]:
    """Run G4.1-G4.4; record every goal and return the results."""
    seed = zlib.crc32(run_id.encode())
    user, other = new_client(config.user), new_client(config.other_user)
    asked = questions(config.questions, seed=seed)
    first_started = time.time()
    first = [user.ask(q) for q in asked]
    first_ended = time.time()
    repeated = [user.ask(q) for q in asked]
    other_started = time.time()
    [other.ask(q) for q in asked]
    other_ended = time.time()
    replay_started = time.time()
    [user.ask(q) for q in replay_workload(config.replay, config.repeat_share, seed=seed + 1)]
    replay_ended = time.time()
    leaks = _leaks(user, other, run_id, config.timeout_s)
    user.close()
    other.close()
    time.sleep(EXPORT_LAG_S)

    g = config.grafana
    cold_p95 = retrieval_quantile(g, 0.95, window_s=first_ended - first_started, at=first_ended)
    warm_p95 = retrieval_quantile(g, 0.95, window_s=other_ended - other_started, at=other_ended)
    first_ms, repeat_ms = _ok_ms(first), _ok_ms(repeated)
    results = [
        GoalResult(
            "G4.1",
            "repeated question p95, end to end",
            percentile(repeat_ms, 95),
            "ms",
            "<=",
            30,
            {"first_p95_ms": percentile(first_ms, 95), "questions": len(asked)},
        ),
        GoalResult(
            "G4.2",
            "query-embedding cache hit rate, other user",
            _hit_rate(g, "embedding", started=other_started, ended=other_ended),
            "%",
            ">=",
            95,
            {"retrieval_p95_cold_ms": cold_p95, "retrieval_p95_embedding_cached_ms": warm_p95},
        ),
        GoalResult(
            "G4.3",
            f"answer-cache hit rate, {config.repeat_share:.0%} repeats",
            _hit_rate(g, "answer", started=replay_started, ended=replay_ended),
            "%",
            ">=",
            25,
            {"questions": config.replay},
        ),
        GoalResult("G4.4", "leaked or stale answers", leaks["violations"], "", "==", 0, leaks),
    ]
    for result in results:
        store.record(run_id, result)
    return results
