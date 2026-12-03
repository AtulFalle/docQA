"""many-docs and query-latency scenarios against fakes."""

import random
from typing import Any

import httpx
import pytest

from docqa_eval.bench import cli, fairness, many_docs, prometheus, query_latency, spelling
from docqa_eval.bench.client import Answer, BackendClient, BenchError, JobOutcome, Upload
from docqa_eval.bench.results import GoalResult


class FakeClient:
    def __init__(self, status: str = "succeeded", answer: Answer | None = None) -> None:
        self.status = status
        self.answer = answer or Answer(200, 0.01, 0.02, True, 0.0, first_delta_s=0.015)
        self.uploads = 0
        self.asked: list[str] = []

    def upload(self, filename: str, content: bytes, *, mime: str) -> Upload:
        self.uploads += 1
        return Upload("d", f"j{self.uploads}")

    def wait_for_job(self, job_id: str, *, timeout_s: float) -> JobOutcome:
        return JobOutcome(self.status, None, 0.0)

    def ask(self, question: str) -> Answer:
        self.asked.append(question)
        return self.answer

    def close(self) -> None:
        return None


class FakeStore:
    def __init__(self) -> None:
        self.recorded: list[GoalResult] = []
        self.limits: dict[str, int] = {}

    def raise_tenant_limits(self, dev_user: str, limits: dict[str, int]) -> str:
        self.limits = limits
        return "tenant-1"

    def ensure_dev_tenant(self, slug: str, subject: str) -> str:
        return "tenant-2"

    def unfinished_jobs(self, tenant_id: str) -> int:
        return 7

    def corpus_size(self) -> dict[str, int]:
        return {"documents": 10, "chunks": 800}

    def record(self, run_id: str, result: GoalResult) -> None:
        self.recorded.append(result)

    def samples(self, *args: Any) -> None:
        return None

    def smallest_corpus_value(self, goal: str, *, max_chunks: int) -> None:
        return None


def test_questions_are_deterministic_and_percentiles_work() -> None:
    assert query_latency.questions(3) == query_latency.questions(3)
    assert query_latency.percentile([], 95) is None
    assert query_latency.percentile([5.0], 95) == 5.0
    assert query_latency.percentile([float(n) for n in range(1, 101)], 50) == pytest.approx(50.5)


class NoSampler:
    peak_gib = 4.0

    def __enter__(self) -> "NoSampler":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_many_docs_raises_limits_uploads_everything_and_records_its_goals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(many_docs.time, "sleep", lambda _s: None)
    monkeypatch.setattr(many_docs, "StackSampler", NoSampler)
    monkeypatch.setattr(many_docs, "oom_killed", list)
    monkeypatch.setattr(
        many_docs, "increase", lambda _g, series, **_k: 9.0 if '"embed"' in series else 0.25
    )
    store = FakeStore()

    results = many_docs.run(
        FakeClient,  # type: ignore[arg-type]  # structural fake
        store,  # type: ignore[arg-type]
        "run-1",
        many_docs.ManyDocsConfig(count=6, pages=1, uploaders=3),
    )

    assert [(r.goal, r.status) for r in results] == [
        ("G2.2", "pass"),
        ("G2.2b", "pass"),
        ("G2.1", "fail"),  # 800 chunks, far from 500k
        ("G2.1a", "pass"),
        ("G2.1c", "pass"),
        ("G1.4", "pass"),
        ("G6.6b", "pass"),
    ]
    assert results[5].value == 90.0  # embed 9 s of 10 s
    assert results[0].details["documents"] == 10
    assert store.limits["max_documents"] == 1_000_000


@pytest.mark.parametrize(("status", "goal_status"), [("succeeded", "pass"), ("failed", "error")])
def test_fairness_times_the_other_tenants_job_behind_the_backlog(
    status: str, goal_status: str
) -> None:
    store = FakeStore()
    clients: list[FakeClient] = []

    def client_as(user: str) -> FakeClient:
        clients.append(FakeClient(status if user == fairness.OTHER_USER else "succeeded"))
        return clients[-1]

    results = fairness.run(
        client_as,  # type: ignore[arg-type]  # structural fake
        store,  # type: ignore[arg-type]
        "run-1",
        fairness.FairnessConfig(backlog=5, uploaders=2),
    )

    assert [(r.goal, r.status) for r in results] == [("G2.3", goal_status)]
    assert results[0].details["tenant_a_unfinished_at_b_upload"] == 7
    assert results[0].details["tenant_a_failed"] == 0
    assert sum(c.uploads for c in clients) == 6
    assert store.recorded == results


def test_query_latency_records_its_goals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(query_latency.time, "sleep", lambda _s: None)
    monkeypatch.setattr(query_latency, "retrieval_quantile", lambda *a, **k: 10.0)
    monkeypatch.setattr(query_latency, "histogram_ms", lambda *a, **k: 5.0)
    store = FakeStore()

    results = query_latency.run(
        FakeClient,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        "run-1",
        query_latency.QueryConfig(sequential=3, users=2, load_seconds=0.05, ingest_docs=3),
        lambda _user: FakeClient(),  # type: ignore[arg-type,return-value]
    )

    assert [(r.goal, r.status) for r in results] == [
        ("G3.1a", "pass"),
        ("G3.1b", "pass"),
        ("G3.2a", "pass"),
        ("G3.2b", "pass"),
        ("G2.4", "pass"),
        ("G3.4", "pass"),
        ("G3.5", "pass"),
        ("G3.6", "pass"),
    ]
    assert results[6].value == 5.0  # 20 ms end to end - 10 retrieval - 5 model
    assert results[3].details["transport_errors"] == 0


def test_query_latency_asks_new_questions_each_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(query_latency.time, "sleep", lambda _s: None)
    monkeypatch.setattr(query_latency, "retrieval_quantile", lambda *a, **k: 20.0)
    monkeypatch.setattr(query_latency, "histogram_ms", lambda *a, **k: 5.0)
    config = query_latency.QueryConfig(sequential=3, users=1, load_seconds=0.01, ingest_docs=0)
    asked = []
    for run_id in ("run-1", "run-2"):
        client = FakeClient()
        query_latency.run(lambda c=client: c, FakeStore(), run_id, config)  # type: ignore[arg-type,misc]
        asked.append(client.asked[:3])

    assert asked[0] != asked[1]


def test_typos_keep_the_first_letter_and_change_each_question() -> None:
    rng = random.Random(1)
    for word in spelling.TOPICS:
        misspelt = spelling.typo(word, rng)
        assert misspelt != word
        assert misspelt[0] == word[0]
    clean, misspelt = spelling.question_pair(1, rng)
    assert clean == "What do the rules say about sabbatical and whistleblower?" != misspelt


def test_spelling_compares_typo_recall_with_clean_recall(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spelling.time, "sleep", lambda _s: None)
    monkeypatch.setattr(spelling, "quantile_ms", lambda *a, **k: 0.4)
    monkeypatch.setattr(
        spelling, "increase", lambda _g, series, **_k: 8.0 if '"fast"' in series else 0.0
    )
    clean = {spelling.question_pair(i, random.Random(0))[0] for i in range(4)}

    deleted: list[str] = []

    class Client(FakeClient):
        def ask(self, question: str) -> Answer:
            found = question in clean or "depreciation" in question  # document 0 keeps it
            return Answer(200, 0.01, 0.02, True, 0.0, ("d",) if found else ())

        def delete(self, document_id: str) -> None:
            deleted.append(document_id)

    results = spelling.run(
        Client,  # type: ignore[arg-type]
        FakeStore(),  # type: ignore[arg-type]
        "run-1",
        spelling.SpellingConfig(documents=4),
    )

    assert [(r.goal, r.value, r.status) for r in results] == [
        ("G8.3", 0.0, "pass"),
        ("G8.4", 0.0, "pass"),
        ("G8.1", 25.0, "fail"),
        ("G8.2", 0.4, "pass"),
    ]
    assert results[2].details["clean_recall_pct"] == 100.0
    assert len(deleted) == 4  # a rerun must not find this run's documents


def test_client_deletes_a_document() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204 if request.url.path.endswith("/d1") else 404)

    client = BackendClient("http://api", transport=httpx.MockTransport(handle))
    client.delete("d1")
    with pytest.raises(BenchError, match="404"):
        client.delete("d2")


def test_retrieval_quantile_reads_prometheus_through_grafana(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter(
        [
            httpx.Response(200, json={"data": {"result": [{"value": [0, "0.0125"]}]}}),
            httpx.Response(200, json={"data": {"result": []}}),
            httpx.Response(200, json={"data": {"result": [{"value": [0, "NaN"]}]}}),
            httpx.Response(502),
        ]
    )
    monkeypatch.setattr(prometheus.httpx, "get", lambda *a, **k: next(replies))

    assert prometheus.retrieval_quantile("http://g", 0.95, window_s=5, at=1.0) == 12.5
    for _ in range(3):
        assert prometheus.retrieval_quantile("http://g", 0.95, window_s=5, at=1.0) is None


@pytest.mark.parametrize(
    ("argv", "scenario"),
    [
        (["many-docs", "--count", "2"], "many_docs"),
        (["query-latency", "--users", "2"], "query_latency"),
        (["spelling", "--documents", "2"], "spelling"),
        (["fairness", "--backlog", "2"], "fairness"),
        (["cache", "--questions", "2"], "cache"),
        (["routing", "--questions", "2"], "routing"),
        (["security"], "security"),
        (["ci-guard"], "ci_guard"),
        (["crash-recovery", "--pages", "2"], "resilience.crash_recovery"),
        (["big-upload", "--size-mib", "1"], "resilience.big_upload"),
    ],
)
def test_cli_dispatches_each_scenario(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], scenario: str
) -> None:
    ran: list[str] = []

    class Store:
        @classmethod
        def connect(cls, dsn: str) -> "Store":
            return cls()

        def start_run(self, *a: Any, **k: Any) -> str:
            return "run-1"

        def finish_run(self, run_id: str) -> None:
            return None

        def close(self) -> None:
            return None

    def fake_run(*_: Any) -> list[GoalResult]:
        ran.append(scenario)
        return [GoalResult("G", "m", 1, "u", "==", 1)]

    monkeypatch.setattr(cli, "ResultsStore", Store)
    monkeypatch.setattr(cli, "_cli", lambda argv: None)
    module, _, function = scenario.partition(".")
    monkeypatch.setattr(getattr(cli, module), function or "run", fake_run)

    assert cli.main(["--label", "t", *argv]) == 0
    assert ran == [scenario]


def test_ask_times_the_stream_and_reports_transport_errors() -> None:
    from docqa_eval.bench.client import BackendClient

    def sse(request: httpx.Request) -> httpx.Response:
        assert request.method == "QUERY"
        done = '{"citations": [{"documentId": "d1"}]}'
        return httpx.Response(
            200, text=f"event: query\ndata: {{}}\n\nevent: done\ndata: {done}\n\n"
        )

    answer = BackendClient("http://api", transport=httpx.MockTransport(sse)).ask("q")
    assert (answer.status, answer.done) == (200, True)
    assert answer.first_event_s is not None
    assert answer.cited == ("d1",)

    def reset(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("reset", request=request)

    failed = BackendClient("http://api", transport=httpx.MockTransport(reset)).ask("q")
    assert (failed.status, failed.done) == (0, False)


class FakeConn:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row
        self.sql: list[str] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> "FakeConn":
        self.sql.append(sql)
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


def test_results_store_reads_corpus_size_and_raises_tenant_limits() -> None:
    from docqa_eval.bench.results import ResultsStore

    assert ResultsStore(FakeConn((3, 90))).corpus_size() == {"documents": 3, "chunks": 90}  # type: ignore[arg-type]

    conn = FakeConn(("tenant-1",))
    assert ResultsStore(conn).raise_tenant_limits("u", {"max_documents": 5}) == "tenant-1"  # type: ignore[arg-type]
    assert "ON CONFLICT (tenant_id) DO UPDATE SET max_documents" in conn.sql[-1]

    conn = FakeConn(("tenant-2",))
    assert ResultsStore(conn).ensure_dev_tenant("b", "u_b") == "tenant-2"  # type: ignore[arg-type]
    assert "ON CONFLICT (tenant_id, idp_issuer, external_subject)" in conn.sql[-1]
    assert ResultsStore(FakeConn((4,))).unfinished_jobs("tenant-1") == 4  # type: ignore[arg-type]
    assert ResultsStore(FakeConn(None)).unfinished_jobs("tenant-1") == 0  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="no id"):
        ResultsStore(FakeConn(None)).ensure_dev_tenant("b", "u_b")  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="seed"):
        ResultsStore(FakeConn(None)).raise_tenant_limits("u", {"max_documents": 5})  # type: ignore[arg-type]
