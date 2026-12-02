"""G7.3 CI guard: retrieval p95 against the committed baseline."""

import json
from pathlib import Path
from typing import Any

import pytest

from docqa_eval.bench import ci_guard, cli, many_docs, query_latency
from docqa_eval.bench.client import BenchError
from docqa_eval.bench.results import GoalResult


class Store:
    def __init__(self) -> None:
        self.recorded: list[GoalResult] = []

    def corpus_size(self) -> dict[str, int]:
        return {"documents": 1000, "chunks": 2000}

    def record(self, run_id: str, result: GoalResult) -> None:
        self.recorded.append(result)


@pytest.fixture
def baseline(tmp_path: Path) -> Path:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"retrieval_ms": {"p50": 20, "p95": 50}, "max_regression": 0.2}))
    return path


def _fake_stack(
    monkeypatch: pytest.MonkeyPatch, p95s: list[float | None], *, failed: float = 0
) -> list[str]:
    salts: list[str] = []

    def ingest(*_: Any) -> list[GoalResult]:
        return [
            GoalResult("G2.2", "throughput", 900.0, "docs/min", ">=", 1000),
            GoalResult("G2.2b", "failed", failed, "docs", "==", 0),
        ]

    def query(*args: Any) -> list[GoalResult]:
        salts.append(args[3].salt)
        p95 = p95s[len(salts) - 1]
        return [
            GoalResult("G3.1a", "p50", 20.0, "ms", "<=", 100),
            GoalResult("G3.1b", "p95", p95, "ms", "<=", 300, {"client_p95_ms": 70.0}),
            GoalResult("G3.2a", "loaded p95", 90.0, "ms", "<=", 500),
        ]

    monkeypatch.setattr(many_docs, "run", ingest)
    monkeypatch.setattr(query_latency, "run", query)
    return salts


def _run(baseline: Path, out: Path | None = None) -> GoalResult:
    config = ci_guard.GuardConfig(baseline=baseline, out=out)
    [result] = ci_guard.run(lambda: None, Store(), "run-1", config)  # type: ignore[arg-type,return-value]
    return result


def test_baseline_limit_is_p95_plus_the_margin(baseline: Path) -> None:
    assert ci_guard.Baseline.load(baseline).limit_ms == 60.0
    assert ci_guard.Baseline.load(ci_guard.BASELINE).max_regression == 0.2


def test_passes_within_the_margin_after_one_attempt(
    monkeypatch: pytest.MonkeyPatch, baseline: Path
) -> None:
    salts = _fake_stack(monkeypatch, [60.0])

    result = _run(baseline)

    assert (result.status, result.value, result.target) == ("pass", 60.0, 60.0)
    assert salts == ["0"]


def test_a_noisy_attempt_is_measured_again_with_new_questions(
    monkeypatch: pytest.MonkeyPatch, baseline: Path
) -> None:
    salts = _fake_stack(monkeypatch, [75.0, 55.0])

    assert _run(baseline).status == "pass"
    assert salts == ["0", "1"]


def test_fails_when_every_attempt_regresses_and_writes_the_summary(
    monkeypatch: pytest.MonkeyPatch, baseline: Path, tmp_path: Path
) -> None:
    _fake_stack(monkeypatch, [75.0, 61.0])

    result = _run(baseline, tmp_path)

    assert (result.status, result.value) == ("fail", 61.0)
    written = json.loads((tmp_path / "ci-guard.json").read_text())
    assert written["status"] == "fail"
    assert len(written["details"]["attempts"]) == 2
    summary = (tmp_path / "ci-guard.md").read_text()
    assert "guard (G7.3): FAIL" in summary
    assert "| attempt 2 | 20.0 | 61.0 | 70.0 |" in summary


@pytest.mark.parametrize(
    ("p95s", "failed", "message"),
    [([50.0], 3.0, "3 of 1000 documents failed"), ([None], 0.0, "p95 not measured")],
)
def test_an_incomplete_run_is_an_error_not_a_verdict(
    monkeypatch: pytest.MonkeyPatch,
    baseline: Path,
    p95s: list[float | None],
    failed: float,
    message: str,
) -> None:
    _fake_stack(monkeypatch, p95s, failed=failed)

    with pytest.raises(BenchError, match=message):
        _run(baseline)


def test_cli_runs_the_guard_with_its_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[ci_guard.GuardConfig] = []

    class CliStore:
        @classmethod
        def connect(cls, dsn: str) -> "CliStore":
            return cls()

        def start_run(self, *a: Any, **k: Any) -> str:
            return "run-1"

        def finish_run(self, run_id: str) -> None:
            return None

        def close(self) -> None:
            return None

    def fake_run(*args: Any) -> list[GoalResult]:
        seen.append(args[3])
        return [GoalResult("G7.3", "p95", 70.0, "ms", "<=", 60)]

    monkeypatch.setattr(cli, "ResultsStore", CliStore)
    monkeypatch.setattr(cli, "_cli", lambda argv: None)
    monkeypatch.setattr(ci_guard, "run", fake_run)

    assert cli.main(["--label", "ci", "ci-guard", "--count", "10", "--attempts", "3"]) == 1
    assert (seen[0].count, seen[0].attempts, seen[0].pages) == (10, 3, 1)
