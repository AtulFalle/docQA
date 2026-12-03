"""G8, spelling mistakes (Discussion #179): a question with typos finds what the clean one finds.

Uploads ``documents`` small text documents, each about two topic words of its own, then asks
one question per document twice: clean, and with a typo in its first topic word (and in the
second too for every other document, so one or two typos per question). Recall is the share of
questions whose answer cites the target document. An answer cites at most ``top_k`` (5) sources;
the fake LLM cites only source [1], so with fake models this is recall@1, stricter than
recall@5. Records:

- G8.1 typo recall ≥ 95 % of clean recall. For the uncorrected baseline, run it once more with
  ``DOCQA_RETRIEVAL__SPELLING=false`` on ai-api;
- G8.2 spelling correction p95 ≤ 2 ms (``docqa.spelling.duration``, from Prometheus);
- G8.3 correctly spelt names and domain terms "corrected" ≤ 2 %: questions about the topic
  words and about people's names, counted by ``docqa.spelling.corrected``;
- G8.4 questions that took the LLM rewrite (slow path) ≤ 10 % of the clean and misspelt
  questions (``docqa.retrieval.path``; needs ``DOCQA_ANSWERING__REWRITE_WEAK=true``).
"""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from docqa_eval.bench.client import BackendClient
from docqa_eval.bench.corpus import make_text
from docqa_eval.bench.prometheus import increase, quantile_ms
from docqa_eval.bench.results import GoalResult, ResultsStore

_TOPICS = (
    "arbitration depreciation sabbatical whistleblower subcontractor indemnity amortization "
    "severance garnishment remuneration fiduciary escrow covenant jurisdiction underwriting "
    "collateral mortgage leasehold easement tenancy statutory deductible actuarial premium "
    "encryption authentication firewall retention gratuity probation accrual payroll addendum "
    "appendix compliance authorization subrogation telecommuting relocation apprenticeship"
)
TOPICS = tuple(_TOPICS.split())
MAX_DOCUMENTS = len(TOPICS) // 2
_LETTERS = "abcdefghijklmnopqrstuvwxyz"

# Correct names and terms that are rare in English: what a spelling corrector must leave alone.
NAMES = (
    "Priya Sharma",
    "Okonkwo",
    "Zbigniew",
    "Nguyen",
    "Siobhan",
    "Xiaoming",
    "Aoife",
    "Tchaikovsky",
    "Kubernetes",
    "PostgreSQL",
    "Qdrant",
    "Grafana",
    "OAuth",
    "Jenkins",
    "Ljubljana",
    "Reykjavik",
    "Szczecin",
    "Ouagadougou",
    "Mbappe",
    "Kowalczyk",
)
_CORRECTED = 'docqa_spelling_corrected_total{service_name="docqa-ai-api"}'
_PATH = 'docqa_retrieval_path_total{{service_name="docqa-ai-api",path="{path}"}}'

# Metrics reach Prometheus late: 10 s OTLP export, then the scrape (over 30 s seen on the stack).
EXPORT_LAG_S = 60
WARM_UP_QUESTIONS = 8


@dataclass(frozen=True)
class SpellingConfig:
    """How many target documents, how long to wait for them, where Grafana is."""

    documents: int = MAX_DOCUMENTS
    timeout_s: float = 600.0
    # ai-api re-reads a tenant's vocabulary at most once a minute.
    settle_s: float = 65.0
    grafana: str = "http://localhost:3002"


def typo(word: str, rng: random.Random) -> str:
    """``word`` with one edit (drop, swap, replace or double a letter), never its first one."""
    while True:
        at = rng.randrange(1, len(word) - 1)
        edits = (
            word[:at] + word[at + 1 :],
            word[:at] + word[at + 1] + word[at] + word[at + 2 :],
            word[:at] + rng.choice(_LETTERS) + word[at + 1 :],
            word[:at] + word[at] + word[at:],
        )
        changed = rng.choice(edits)
        if changed != word:
            return changed


def topics(index: int) -> tuple[str, str]:
    """The two topic words of document ``index``."""
    return TOPICS[2 * index], TOPICS[2 * index + 1]


def question_pair(index: int, rng: random.Random) -> tuple[str, str]:
    """The clean question about document ``index``, and the same with one or two typos."""
    first, second = topics(index)
    misspelt = typo(second, rng) if index % 2 else second
    template = "What do the rules say about {} and {}?"
    return template.format(first, second), template.format(typo(first, rng), misspelt)


def _document(index: int, tag: str) -> bytes:
    first, second = topics(index)
    lines = [f"These rules cover {first} and {second}. Ask HR about {first} or {second}."] * 3
    return "\n".join(lines).encode() + b"\n\n" + make_text(1, seed=index, tag=tag)


def _recall(client: BackendClient, asked: list[tuple[str, str]]) -> float:
    hits = sum(target in client.ask(question).cited for question, target in asked)
    return hits / len(asked) * 100


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: SpellingConfig,
) -> list[GoalResult]:
    """Upload the target documents, ask clean and misspelt questions, record G8.1 and G8.2."""
    client = new_client()
    count = min(config.documents, MAX_DOCUMENTS)
    uploads = [
        client.upload(
            f"bench-spelling-{run_id[:8]}-{i}.txt",
            _document(i, f"{run_id}-spelling-{i}"),
            mime="text/plain",
        )
        for i in range(count)
    ]
    for upload in uploads:
        client.wait_for_job(upload.job_id, timeout_s=config.timeout_s)
    time.sleep(config.settle_s)
    rng = random.Random(8)  # noqa: S311 - synthetic text
    pairs = [question_pair(i, rng) for i in range(count)]
    # Warm-up, not timed and never repeated (so not answer-cache hits later): each ai-api process
    # loads its speller on its first question, and its latency series must exist before the
    # window so ``increase()`` counts every timed sample.
    for i in range(WARM_UP_QUESTIONS):
        client.ask(f"warm-up question {i} for {run_id}")
    time.sleep(EXPORT_LAG_S)
    terms = [*NAMES, *(word for i in range(count) for word in topics(i))]
    terms_started = time.time()
    for term in terms:
        client.ask(f"What do the rules say about {term}?")
    time.sleep(EXPORT_LAG_S)  # the terms' corrections land before the misspelt questions start
    started = time.time()
    clean = _recall(client, [(c, u.document_id) for (c, _), u in zip(pairs, uploads, strict=True)])
    typos = _recall(client, [(t, u.document_id) for (_, t), u in zip(pairs, uploads, strict=True)])
    # Topic words are fixed per index, so a later run must not find this run's documents.
    for upload in uploads:
        client.delete(upload.document_id)
    client.close()
    details = {
        "documents": count,
        "clean_recall_pct": round(clean, 1),
        "typo_recall_pct": round(typos, 1),
    }
    time.sleep(EXPORT_LAG_S)  # let the last export and scrape land, then include them
    now = time.time()
    p95 = quantile_ms(
        config.grafana, "docqa_spelling_duration_seconds", 0.95, window_s=now - started, at=now
    )
    corrected = increase(config.grafana, _CORRECTED, window_s=started - terms_started, at=started)
    paths = {
        path: increase(config.grafana, _PATH.format(path=path), window_s=now - started, at=now)
        for path in ("fast", "rewrite")
    }
    asked = sum(paths.values())
    results = [
        GoalResult(
            "G8.3",
            "correct names and terms changed",
            round(corrected / len(terms) * 100, 1),
            "%",
            "<=",
            2,
            {"terms": len(terms), "corrected": int(corrected)},
        ),
        GoalResult(
            "G8.4",
            "questions taking the LLM rewrite",
            round(paths["rewrite"] / asked * 100, 1) if asked else None,
            "%",
            "<=",
            10,
            {k: int(v) for k, v in paths.items()},
        ),
        GoalResult(
            "G8.1",
            "typo recall vs clean recall",
            round(typos / clean * 100, 1) if clean else None,
            "%",
            ">=",
            95,
            details,
        ),
        GoalResult("G8.2", "spelling correction p95", p95, "ms", "<=", 2, details),
    ]
    for result in results:
        store.record(run_id, result)
    return results
