"""G7.3, CI performance guard (Discussion #179): retrieval p95 must not regress by more than 20 %.

A small-scale run with fake models: ``count`` one-page documents through many-docs, then
query-latency with a few users. The one-user retrieval p95 (G3.1b, from Prometheus) is compared
with the committed baseline, ``eval/benchmarks/ci-retrieval-baseline.json``; above
``p95 x (1 + max_regression)`` the run fails.

Shared CI runners are noisy, so a p95 over the limit is measured again with new questions (a
cold cache) and the run fails only when every attempt is over it. Updating the baseline is a
reviewed commit.
"""

import argparse
import json
import os
import platform
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from docqa_eval.bench import many_docs, query_latency
from docqa_eval.bench.client import BackendClient, BenchError
from docqa_eval.bench.results import GoalResult, ResultsStore

BASELINE = Path("eval/benchmarks/ci-retrieval-baseline.json")


@dataclass(frozen=True)
class Baseline:
    """Committed retrieval latency for the CI-scale run, and the regression it tolerates."""

    p50_ms: float
    p95_ms: float
    max_regression: float

    @property
    def limit_ms(self) -> float:
        """The highest p95 that still passes."""
        return round(self.p95_ms * (1 + self.max_regression), 1)

    @classmethod
    def load(cls, path: Path) -> "Baseline":
        """Read the baseline JSON file."""
        data = json.loads(path.read_text(encoding="utf-8"))
        retrieval = data["retrieval_ms"]
        return cls(float(retrieval["p50"]), float(retrieval["p95"]), float(data["max_regression"]))


@dataclass(frozen=True)
class GuardConfig:
    """The CI-scale scenario: corpus size, questions, load, attempts and where to write."""

    baseline: Path = BASELINE
    count: int = 1000
    pages: int = 1
    uploaders: int = 8
    sequential: int = 300
    users: int = 4
    load_seconds: float = 20.0
    attempts: int = 2
    grafana: str = "http://localhost:3002"
    timeout_s: float = 900.0
    dev_user: str = "u_eng_1"
    out: Path | None = None


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The ``ci-guard`` options; defaults are the CI-scale scenario the baseline was measured on."""
    defaults = GuardConfig()
    parser.add_argument("--baseline", type=Path, default=defaults.baseline)
    parser.add_argument("--count", type=int, default=defaults.count)
    parser.add_argument("--pages", type=int, default=defaults.pages)
    parser.add_argument("--uploaders", type=int, default=defaults.uploaders)
    parser.add_argument("--sequential", type=int, default=defaults.sequential)
    parser.add_argument("--users", type=int, default=defaults.users)
    parser.add_argument("--seconds", type=float, default=defaults.load_seconds)
    parser.add_argument("--attempts", type=int, default=defaults.attempts)
    parser.add_argument("--grafana", default=defaults.grafana)
    parser.add_argument("--timeout", type=float, default=defaults.timeout_s)
    parser.add_argument("--out", type=Path, default=None, help="directory for JSON + Markdown")


def from_args(args: argparse.Namespace) -> GuardConfig:
    """The config from parsed ``ci-guard`` options."""
    return GuardConfig(
        baseline=args.baseline,
        count=args.count,
        pages=args.pages,
        uploaders=args.uploaders,
        sequential=args.sequential,
        users=args.users,
        load_seconds=args.seconds,
        attempts=args.attempts,
        grafana=args.grafana,
        timeout_s=args.timeout,
        dev_user=args.dev_user,
        out=args.out,
    )


def _ingest(
    new_client: Callable[[], BackendClient], store: ResultsStore, run_id: str, config: GuardConfig
) -> dict[str, Any]:
    ingest = many_docs.ManyDocsConfig(
        count=config.count,
        pages=config.pages,
        uploaders=config.uploaders,
        timeout_s=config.timeout_s,
        dev_user=config.dev_user,
    )
    results = {r.goal: r for r in many_docs.run(new_client, store, run_id, ingest)}
    failed = results["G2.2b"].value
    if failed:
        raise BenchError(f"{failed:.0f} of {config.count} documents failed to ingest")
    return {"docs_per_min": results["G2.2"].value, **store.corpus_size()}


def _measure(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: GuardConfig,
    attempt: int,
) -> dict[str, Any]:
    query = query_latency.QueryConfig(
        sequential=config.sequential,
        users=config.users,
        load_seconds=config.load_seconds,
        grafana=config.grafana,
        salt=str(attempt),
        ingest_docs=0,
    )
    results = {r.goal: r for r in query_latency.run(new_client, store, run_id, query)}
    p95 = results["G3.1b"]
    if p95.value is None:
        raise BenchError("retrieval p95 not measured (Prometheus through Grafana)")
    return {
        "p50_ms": results["G3.1a"].value,
        "p95_ms": p95.value,
        "client_p95_ms": p95.details.get("client_p95_ms"),
        "loaded_p95_ms": results["G3.2a"].value,
    }


def run(
    new_client: Callable[[], BackendClient],
    store: ResultsStore,
    run_id: str,
    config: GuardConfig,
) -> list[GoalResult]:
    """Ingest the CI corpus, measure retrieval p95 and record it against the baseline (G7.3)."""
    baseline = Baseline.load(config.baseline)
    corpus = _ingest(new_client, store, run_id, config)
    attempts: list[dict[str, Any]] = []
    for attempt in range(config.attempts):
        attempts.append(_measure(new_client, store, run_id, config, attempt))
        if attempts[-1]["p95_ms"] <= baseline.limit_ms:
            break
    details = {
        "baseline": asdict(baseline),
        "attempts": attempts,
        "corpus": corpus,
        "machine": {"os": platform.platform(), "cpus": os.cpu_count()},
        "config": {k: str(v) for k, v in asdict(config).items()},
    }
    result = GoalResult(
        "G7.3",
        "CI retrieval p95, one user",
        min(a["p95_ms"] for a in attempts),
        "ms",
        "<=",
        baseline.limit_ms,
        details,
    )
    store.record(run_id, result)
    publish(result, config.out)
    return [result]


def markdown(result: GoalResult) -> str:
    """A short Markdown summary: verdict, baseline, limit and every attempt."""
    baseline = result.details["baseline"]
    corpus = result.details["corpus"]
    rows = [
        f"| attempt {i} | {a['p50_ms']} | {a['p95_ms']} | {a['client_p95_ms']} |"
        for i, a in enumerate(result.details["attempts"], start=1)
    ]
    return "\n".join(
        [
            f"### Retrieval p95 guard (G7.3): {result.status.upper()}",
            "",
            (
                f"p95 {result.value} ms, limit {result.target} ms "
                f"(baseline {baseline['p95_ms']} ms + {baseline['max_regression']:.0%})."
            ),
            f"Corpus: {corpus['documents']} documents, {corpus['chunks']} chunks.",
            "",
            "| | retrieval p50 ms | retrieval p95 ms | client p95 ms |",
            "| --- | --- | --- | --- |",
            f"| baseline | {baseline['p50_ms']} | {baseline['p95_ms']} | |",
            *rows,
            "",
        ]
    )


def publish(result: GoalResult, out: Path | None) -> None:
    """Print the Markdown summary; write ``ci-guard.json`` and ``ci-guard.md`` to ``out``."""
    text = markdown(result)
    sys.stdout.write(text)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        payload = {**asdict(result), "status": result.status}
        (out / "ci-guard.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        (out / "ci-guard.md").write_text(text, encoding="utf-8")
