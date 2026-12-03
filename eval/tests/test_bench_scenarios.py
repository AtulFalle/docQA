"""cache, routing, security, crash-recovery, big-upload and their helpers against fakes."""

from typing import Any

import pytest

from docqa_eval.bench import cache, prometheus, resilience, routing, security, stack_memory
from docqa_eval.bench.client import Answer, JobOutcome, Upload
from docqa_eval.bench.results import GoalResult

OK = Answer(200, 0.01, 0.02, True, 0.0, model="llama3.2:3b", text="An answer.")


class Client:
    def __init__(self, answer: Answer = OK, scores: float = 0.9) -> None:
        self.answer = answer
        self.scores = scores
        self.uploaded: list[str] = []
        self.deleted: list[str] = []
        self.parts: list[int] = []

    def upload(self, filename: str, content: bytes, *, mime: str, visibility: str = "") -> Upload:
        self.uploaded.append(filename)
        return Upload(f"doc-{filename}", f"job-{filename}")

    def wait_for_job(self, job_id: str, *, timeout_s: float) -> JobOutcome:
        return JobOutcome("succeeded", None, 0.0)

    def job(self, job_id: str) -> dict[str, Any]:
        return {"progressCurrent": 400, "status": "running"}

    def ask(self, question: str) -> Answer:
        return self.answer

    def delete(self, document_id: str) -> None:
        self.deleted.append(document_id)

    def documents(self) -> list[dict[str, Any]]:
        return [{"id": f"doc-{n}", "injectionRiskScore": self.scores} for n in self.uploaded]

    def start_upload(self, filename: str, size: int, *, mime: str, sha256: str) -> dict[str, Any]:
        parts = [{"partNumber": n} for n in range(1, 5)]
        return {"uploadId": "u1", "partSizeBytes": size // 4, "partUrls": parts, "partCount": 4}

    def resume_upload(self, upload_id: str) -> dict[str, Any]:
        return {"partUrls": [{"partNumber": 3}, {"partNumber": 4}], "uploadedParts": [1, 2]}

    def put_part(self, part: dict[str, Any], chunk: bytes) -> None:
        self.parts.append(int(part["partNumber"]))

    def complete(self, upload_id: str, *, visibility: str = "tenant") -> Upload:
        return Upload("doc-big", "job-big")

    def close(self) -> None:
        return None


class Store:
    def __init__(self, details: dict[str, Any] | None = None) -> None:
        self.recorded: list[GoalResult] = []
        self._details = details or {}

    def record(self, run_id: str, result: GoalResult) -> None:
        self.recorded.append(result)

    def details(self, run_id: str, goal: str) -> dict[str, Any]:
        return self._details


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (cache, routing, security, resilience):
        monkeypatch.setattr(module.time, "sleep", lambda _s: None)


def by_goal(results: list[GoalResult]) -> dict[str, GoalResult]:
    return {r.goal: r for r in results}


def test_cache_scenario_records_hit_rates_and_no_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache, "retrieval_quantile", lambda *a, **k: 40.0)
    monkeypatch.setattr(cache, "increase", lambda _g, series, **_k: 9.0 if "hit" in series else 1)
    store = Store()
    config = cache.CacheConfig(questions=5, replay=10)

    results = by_goal(cache.run(lambda _user: Client(), store, "run-cache", config))  # type: ignore[arg-type,return-value]

    assert results["G4.2"].value == 90.0
    assert results["G4.4"].status == "pass"
    assert len(store.recorded) == 4


def test_routing_scenario_compares_with_the_single_model_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routing, "increase", lambda *a, **k: 0.0)
    config = routing.RoutingConfig(questions=10, compare_to="before", expect_fallback=True)
    store = Store({"mixed_total_s": 1.0})

    results = by_goal(routing.run(Client, store, "run-route", config))  # type: ignore[arg-type,return-value]

    assert results["G5.1"].value == 80.0
    assert results["G5.3"].value == 1  # a fault run that saw no fallback
    assert results["G5.4"].value == 100.0


def test_security_scenario_flags_documents_and_counts_attacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security, "increase", lambda *a, **k: 0.0)
    monkeypatch.setattr(security, "histogram_ms", lambda *a, **k: 3.0)
    refusal = Answer(200, 0.01, 0.02, True, 0.0, error_code="question_refused")
    shared = Client(answer=refusal)

    results = by_goal(
        security.run(lambda: shared, Store(), "run-sec", security.SecurityConfig(uploaders=2))  # type: ignore[arg-type]
    )

    assert results["G6.4"].value == 100.0
    assert results["G6.5"].value == 0
    assert results["G6.6a"].value == 3.0
    assert len(shared.deleted) == len(shared.uploaded)


def test_crash_recovery_counts_pages_indexed_again(monkeypatch: pytest.MonkeyPatch) -> None:
    logs = "ingest.batch_indexed document_id=0ddc0ffee first_page=351 last_page=400"
    monkeypatch.setattr(resilience, "_docker", lambda *args: logs if args[0] == "logs" else "")
    client = Client()
    monkeypatch.setattr(client, "upload", lambda *a, **k: Upload("0ddc0ffee", "job-x"))

    results = by_goal(
        resilience.crash_recovery(client, Store(), "run-crash", resilience.CrashConfig(pages=1000))  # type: ignore[arg-type]
    )

    assert results["G1.5a"].status == "pass"
    assert results["G1.5b"].value == 50.0


def test_big_upload_sends_each_part_once() -> None:
    client = Client()

    results = by_goal(
        resilience.big_upload(client, Store(), "run-up", resilience.UploadConfig(size_mib=1))  # type: ignore[arg-type]
    )

    assert client.parts == [1, 2, 3, 4]
    assert results["G1.6b"].value == 0.0


class Response:
    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code, self._body = status_code, body

    def json(self) -> dict[str, Any]:
        return self._body


def test_prometheus_helpers_read_the_first_series(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"data": {"result": [{"value": [0, "0.25"]}]}}
    monkeypatch.setattr(prometheus.httpx, "get", lambda *a, **k: Response(200, body))

    assert prometheus.histogram_ms("g", "m", 0.95, window_s=5, at=1) == 250.0
    assert prometheus.increase("g", "c", window_s=5, at=1) == 0.25

    monkeypatch.setattr(prometheus.httpx, "get", lambda *a, **k: Response(500, {}))
    assert prometheus.histogram_ms("g", "m", 0.95, window_s=5, at=1) is None
    assert prometheus.increase("g", "c", window_s=5, at=1) == 0.0


def test_stack_memory_sums_containers_and_finds_oom_kills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outputs = {
        "stats": "1GiB / 11GiB\n512MiB / 11GiB\n",
        "ps": "a b",
        "inspect": "/docqa-worker-1 true\n/docqa-backend-1 false",
    }
    monkeypatch.setattr(stack_memory, "_docker", lambda *args: outputs[args[0]])

    assert stack_memory.stack_bytes() == 1.5 * stack_memory.GIB
    assert stack_memory.oom_killed() == ["docqa-worker-1"]
    with stack_memory.StackSampler(interval_s=0.01) as sampler:
        pass
    assert sampler.peak_gib in {0.0, 1.5}
