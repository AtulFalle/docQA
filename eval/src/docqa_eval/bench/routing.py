"""G5, LLM routing (Discussion #179): a mixed workload is faster with the router, never failing.

Run it twice on the same corpus: once with a single large model (``providers.llm`` = ``ollama``
with ``qwen2.5:7b``), once with ``routed`` (README, "Real models"), and give the second run
``--compare-to <first run id>``. For G5.3, run with the small route pointed at a model that
does not exist and ``--expect-fallback``. Questions come from the run id, so the answer cache
never serves them. Records:

- G5.1 total workload time reduction vs the compared run ≥ 30 % (only with ``--compare-to``);
- G5.2 answers refused for an oversize prompt = 0;
- G5.3 failures surfaced to the user = 0 (with ``--expect-fallback``: and fallbacks seen);
- G5.4 answers that record the model which wrote them = 100 %.
"""

import random
import time
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from docqa_eval.bench.client import BackendClient
from docqa_eval.bench.corpus import WORDS
from docqa_eval.bench.prometheus import increase
from docqa_eval.bench.query_latency import HTTP_OK
from docqa_eval.bench.results import GoalResult, ResultsStore

EXPORT_LAG_S = 60
_ROUTED = 'docqa_llm_routed_total{{service_name="docqa-ai-api",outcome="{outcome}"}}'
_SIMPLE = (
    "What is the {a} {b}?",
    "Who approves {a} for {b}?",
    "When does the {a} rule start?",
    "How many days of {a} apply to {b}?",
)
_HARD = (
    "Why does the {a} policy treat {b} differently from {c}? Explain step by step.",
    "Compare the {a} and {b} rules and summarise the differences for {c}.",
    "Explain how {a} affects {b} and what the trade-offs are for {c}.",
)


@dataclass(frozen=True)
class RoutingConfig:
    """Workload size and mix, and what to compare against."""

    questions: int = 100
    simple_share: float = 0.6
    compare_to: str | None = None
    expect_fallback: bool = False
    grafana: str = "http://localhost:3002"


def workload(count: int, simple_share: float, *, seed: int) -> list[tuple[str, str]]:
    """``(kind, question)`` pairs: short lookups and questions that need reasoning."""
    rng = random.Random(seed)  # noqa: S311 - synthetic workload
    pairs = []
    for _ in range(count):
        kind = "simple" if rng.random() < simple_share else "hard"
        template = rng.choice(_SIMPLE if kind == "simple" else _HARD)
        words = {k: rng.choice(WORDS) for k in "abc"}
        pairs.append((kind, template.format(**words)))
    return pairs


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: RoutingConfig,
) -> list[GoalResult]:
    """Run the mixed workload; record G5.1-G5.4 and return the results."""
    client = new_client()
    asked = workload(config.questions, config.simple_share, seed=zlib.crc32(run_id.encode()))
    started = time.time()
    answers = [client.ask(q) for _, q in asked]
    ended = time.time()
    client.close()
    time.sleep(EXPORT_LAG_S)

    ok = [a for a in answers if a.status == HTTP_OK and a.done and not a.error_code]
    failed = [a for a in answers if a not in ok]
    oversize = sum(a.error_code == "context_too_long" for a in answers)
    generated = [a for a in ok if a.model and a.model != "none"]
    answered = [a for a in ok if not a.abstained]
    total_s = round(sum(a.total_s for a in answers), 2)
    by_kind: dict[str, float] = {}
    for (kind, _), answer in zip(asked, answers, strict=True):
        by_kind[kind] = by_kind.get(kind, 0.0) + answer.total_s
    window = ended - started
    routed = {
        outcome: int(
            increase(config.grafana, _ROUTED.format(outcome=outcome), window_s=window, at=ended)
        )
        for outcome in ("ok", "fallback", "failed")
    }
    workload_details = {
        "questions": len(answers),
        "mixed_total_s": total_s,
        "seconds_by_kind": {k: round(v, 2) for k, v in by_kind.items()},
        "answers_by_model": dict(Counter(a.model for a in ok)),
        "routed_calls": routed,
    }
    results = [
        GoalResult(
            "G5.2", "answers refused for prompt size", oversize, "", "==", 0, workload_details
        ),
        GoalResult(
            "G5.3",
            "failures surfaced to the user",
            len(failed) + (1 if config.expect_fallback and not routed["fallback"] else 0),
            "",
            "==",
            0,
            {"errors": dict(Counter(a.error_code or str(a.status) for a in failed)), **routed},
        ),
        GoalResult(
            "G5.4",
            "answers recording their model",
            round(len(generated) / len(answered) * 100, 1) if answered else None,
            "%",
            "==",
            100,
            {"answered": len(answered)},
        ),
    ]
    if config.compare_to:
        before = store.details(config.compare_to, "G5.2").get("mixed_total_s")
        reduction = round((before - total_s) / before * 100, 1) if before else None
        results.insert(
            0,
            GoalResult(
                "G5.1",
                "mixed workload time saved vs single model",
                reduction,
                "%",
                ">=",
                30,
                {"baseline_run": config.compare_to, "baseline_total_s": before, "total_s": total_s},
            ),
        )
    for result in results:
        store.record(run_id, result)
    return results
