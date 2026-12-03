"""Benchmark harness against fakes: HTTP, docker, the results database, and the CLI."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from docqa_eval.bench import cli, large_docs
from docqa_eval.bench import client as client_module
from docqa_eval.bench import sampler as sampler_module
from docqa_eval.bench.client import BackendClient, BenchError, JobOutcome, Upload
from docqa_eval.bench.large_docs import LargeDocsConfig
from docqa_eval.bench.results import GoalResult, ResultsStore
from docqa_eval.bench.sampler import MemorySampler, Sample

# --- BackendClient over a fake HTTP server -----------------------------------------------------


def backend(
    statuses: list[str], *, start_status: int = 201
) -> tuple[httpx.MockTransport, list[str]]:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path == "/api/v1/uploads":
            body = json.loads(request.content)
            assert body["sizeBytes"] == 5
            assert len(body["sha256"]) == 64
            plan = {
                "uploadId": "up-1",
                "partSizeBytes": 3,
                "partUrls": [
                    {"partNumber": 1, "url": "http://web/docqa-raw/p1"},
                    {"partNumber": 2, "url": "http://web/docqa-raw/p2"},
                ],
            }
            return httpx.Response(start_status, json=plan)
        if path.startswith("/docqa-raw/"):
            return httpx.Response(200)
        if path == "/api/v1/uploads/up-1/complete":
            return httpx.Response(202, json={"documentId": "d-1", "jobId": "j-1"})
        if path == "/api/v1/jobs/j-1":
            return httpx.Response(200, json={"id": "j-1", "status": statuses.pop(0)})
        return httpx.Response(404)

    return httpx.MockTransport(handle), seen


def test_upload_sends_every_part_then_completes() -> None:
    transport, seen = backend([])
    client = BackendClient("http://api", dev_user="u_eng_1", transport=transport)

    assert client.upload("a.pdf", b"12345", mime="application/pdf") == Upload("d-1", "j-1")
    assert seen == [
        "POST /api/v1/uploads",
        "PUT /docqa-raw/p1",
        "PUT /docqa-raw/p2",
        "POST /api/v1/uploads/up-1/complete",
    ]
    client.close()


def test_upload_reports_a_refused_start() -> None:
    transport, _ = backend([], start_status=409)
    client = BackendClient("http://api", token="t", transport=transport)
    with pytest.raises(BenchError, match="409"):
        client.upload("a.pdf", b"12345", mime="application/pdf")


def test_wait_for_job_polls_until_it_ends_or_times_out() -> None:
    transport, _ = backend(["queued", "running", "succeeded"])
    client = BackendClient("http://api", transport=transport)
    assert client.wait_for_job("j-1", timeout_s=5, poll_s=0).status == "succeeded"

    transport, _ = backend(["running"] * 100)
    client = BackendClient("http://api", transport=transport)
    with pytest.raises(BenchError, match="did not finish"):
        client.wait_for_job("j-1", timeout_s=0.05, poll_s=0.01)


def test_idempotent_calls_survive_a_reset_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.time, "sleep", lambda _s: None)
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ReadError("connection reset", request=request)
        return httpx.Response(200, json={"id": "j-1", "status": "succeeded"})

    client = BackendClient("http://api", transport=httpx.MockTransport(flaky))
    assert client.wait_for_job("j-1", timeout_s=5, poll_s=0).status == "succeeded"
    assert calls["n"] == 3

    def always_reset(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("connection reset", request=request)

    broken = BackendClient("http://api", transport=httpx.MockTransport(always_reset))
    with pytest.raises(httpx.ReadError):
        broken.wait_for_job("j-1", timeout_s=5, poll_s=0)


# --- MemorySampler with a fake docker CLI ------------------------------------------------------


def test_sampler_reads_the_cgroup_until_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = iter([0, 1, 0, 0])

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["docker", "exec", "worker"]
        code = next(replies, 0)
        return subprocess.CompletedProcess(argv, code, stdout="anon 1048576\nfile 1048576\n")

    monkeypatch.setattr(sampler_module.subprocess, "run", fake_run)
    with MemorySampler("worker", interval_s=0.01) as memory:
        while len(memory.samples) < 2:
            pass

    assert memory.peak_anon_mib == 1.0
    assert memory.peak_total_mib == 2.0


def test_an_empty_sampler_reports_zero() -> None:
    assert MemorySampler("worker").peak_total_mib == 0.0


# --- ResultsStore with a fake connection -------------------------------------------------------


class FakeConn:
    def __init__(self) -> None:
        self.sql: list[str] = []
        self.rows: list[tuple[Any, ...]] = []
        self.closed = False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> "FakeConn":
        words = sql.split()
        table = next(w for w in words if w.startswith("bench."))
        self.sql.append(f"{words[0]} {table}")
        return self

    def fetchone(self) -> tuple[str] | None:
        return ("run-1",)

    def cursor(self) -> "FakeConn":
        return self

    def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        self.rows.extend(rows)

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def test_results_store_writes_runs_goals_and_samples() -> None:
    conn = FakeConn()
    store = ResultsStore(conn)  # type: ignore[arg-type]  # structural fake

    config = {"out": Path("dist")}  # CLI options such as ci-guard --out are paths
    run_id = store.start_run("lbl", git_commit="abc", machine={}, config=config)
    store.record(run_id, GoalResult("G1.1", "m", 1, "bool", "==", 1))
    store.samples(run_id, "s", "MiB", [(datetime.now(UTC), 1.0)])
    store.samples(run_id, "s", "MiB", [])
    store.finish_run(run_id)
    store.close()

    assert run_id == "run-1"
    assert conn.sql == ["INSERT bench.runs", "INSERT bench.results", "UPDATE bench.runs"]
    assert len(conn.rows) == 1
    assert conn.closed


# --- The G1 scenario with fake client, store and sampler ---------------------------------------


class FakeSampler:
    def __init__(self, anon: float) -> None:
        self.samples = [Sample(datetime.now(UTC), anon, anon + 50)]
        self.peak_anon_mib = anon
        self.peak_total_mib = anon + 50

    def __enter__(self) -> "FakeSampler":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeClient:
    def __init__(self, statuses: list[str]) -> None:
        self.statuses = statuses
        self.uploads: list[str] = []

    def upload(self, filename: str, content: bytes, *, mime: str) -> Upload:
        self.uploads.append(filename)
        return Upload("d", f"j{len(self.uploads)}")

    def wait_for_job(self, job_id: str, *, timeout_s: float) -> JobOutcome:
        return JobOutcome(self.statuses.pop(0), None, 1e9)


class RecordingStore:
    def __init__(self) -> None:
        self.recorded: list[GoalResult] = []
        self.series: list[str] = []

    def samples(self, run_id: str, series: str, unit: str, points: Any) -> None:
        self.series.append(series)

    def record(self, run_id: str, result: GoalResult) -> None:
        self.recorded.append(result)


def test_the_g1_scenario_records_four_goals(monkeypatch: pytest.MonkeyPatch) -> None:
    anon = iter([200.0, 204.0])
    monkeypatch.setattr(large_docs, "MemorySampler", lambda _c: FakeSampler(next(anon)))
    client, store = FakeClient(["succeeded", "succeeded"]), RecordingStore()

    results = large_docs.run(client, store, "run-1", LargeDocsConfig(small_pages=2, large_pages=4))  # type: ignore[arg-type]

    assert [r.goal for r in results] == ["G1.1", "G1.2a", "G1.2b", "G1.3"]
    assert [r.goal for r in store.recorded] == ["G1.1", "G1.2a", "G1.2b", "G1.3"]
    assert "worker_memory_anon_large" in store.series


def test_the_g1_scenario_stops_when_the_warm_up_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(large_docs, "MemorySampler", lambda _c: FakeSampler(100.0))
    with pytest.raises(BenchError, match="warm-up"):
        large_docs.run(FakeClient(["failed"]), RecordingStore(), "r", LargeDocsConfig(2, 4))  # type: ignore[arg-type]


# --- The CLI -----------------------------------------------------------------------------------


@pytest.fixture
def stubbed_cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"results": [], "error": None}

    class Store:
        @classmethod
        def connect(cls, dsn: str) -> "Store":
            return cls()

        def start_run(self, *a: Any, **k: Any) -> str:
            return "run-9"

        def finish_run(self, run_id: str) -> None:
            state["finished"] = run_id

        def close(self) -> None:
            return None

    def fake_run(*_: Any) -> list[GoalResult]:
        if state["error"]:
            raise BenchError(state["error"])
        return state["results"]

    monkeypatch.setattr(cli, "ResultsStore", Store)
    monkeypatch.setattr(
        cli, "BackendClient", lambda *a, **k: type("C", (), {"close": lambda s: None})()
    )
    monkeypatch.setattr(cli.large_docs, "run", fake_run)
    monkeypatch.setattr(cli, "_cli", lambda argv: None)
    return state


ARGS = ["--label", "t", "large-docs", "--small-pages", "2", "--large-pages", "4"]


def test_cli_exit_code_follows_the_goals(
    stubbed_cli: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    stubbed_cli["results"] = [GoalResult("G1.1", "m", 1, "bool", "==", 1)]
    assert cli.main(ARGS) == 0
    assert "1 / 1 goals met" in capsys.readouterr().out
    assert stubbed_cli["finished"] == "run-9"

    stubbed_cli["results"] = [GoalResult("G1.3", "m", 10, "pages/min", ">=", 2000)]
    assert cli.main(ARGS) == 1


def test_cli_reports_a_failed_run(stubbed_cli: dict[str, Any]) -> None:
    stubbed_cli["error"] = "job did not finish"
    assert cli.main(ARGS) == 2
    assert stubbed_cli["finished"] == "run-9"


def test_machine_info_without_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_cli", lambda argv: None)
    info = cli.machine()
    assert info["docker_cpus"] is None
    assert info["cpus"]
