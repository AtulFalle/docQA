"""What one answer reports: metrics, OpenTelemetry spans and Langfuse events."""

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from docqa_ai_api.dev_corpus import dev_group_id, dev_tenant_id, dev_user_id, load_dev_corpus
from docqa_ai_api.observability import AnswerMetrics, AnswerObserver
from docqa_ai_api.services.answering import AnswerDelta, Answerer, AnswerFinished
from docqa_ai_api.services.indexing import Indexer
from docqa_ai_api.services.retrieval import Retriever, VectorSearch
from docqa_core.config import AnsweringSettings
from docqa_core.domain import Principal
from docqa_core.domain.errors import ProviderTimeoutError
from docqa_core.providers.fakes import (
    FakeEmbedder,
    FakeLLM,
    InMemoryVectorStore,
    LexicalReranker,
    ParagraphChunker,
    PlainTextParser,
)

CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"
TENANT = "tenant_demo"
QUESTION = "How many days of annual leave do employees get?"


class ListSink:
    """Keeps every emitted event."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, events: list[dict[str, Any]]) -> None:
        self.events.extend(events)

    async def aclose(self) -> None:
        return None

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [item["body"] for item in self.events if item["type"] == kind]


class Signals:
    """An observer wired to in-memory metrics, spans and Langfuse events."""

    def __init__(self, *, capture_content: bool = False) -> None:
        self.sink = ListSink()
        self.reader = InMemoryMetricReader()
        self.spans = InMemorySpanExporter()
        tracer_provider = TracerProvider()
        tracer_provider.add_span_processor(SimpleSpanProcessor(self.spans))
        meter = MeterProvider(metric_readers=[self.reader]).get_meter("test")
        self.observer = AnswerObserver(
            sink=self.sink,
            metrics=AnswerMetrics.create(meter),
            capture_content=capture_content,
            environment="local",
            tracer=tracer_provider.get_tracer("test"),
        )

    def points(self, name: str) -> list[tuple[dict[str, Any], Any]]:
        data = self.reader.get_metrics_data()
        found: list[tuple[dict[str, Any], Any]] = []
        if data is None:
            return found
        for resource in data.resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    if metric.name == name:
                        found.extend(
                            (dict(point.attributes or {}), point)
                            for point in metric.data.data_points
                        )
        return found

    def span_names(self) -> list[str]:
        return [span.name for span in self.spans.get_finished_spans()]


def principal(*groups: str) -> Principal:
    return Principal(
        tenant_id=dev_tenant_id(TENANT),
        user_id=dev_user_id(TENANT, "asha"),
        group_ids=frozenset(dev_group_id(TENANT, group) for group in groups),
    )


async def make_answerer(llm: FakeLLM | None = None) -> Answerer:
    embedder, store = FakeEmbedder(dimension=512), InMemoryVectorStore()
    indexer = Indexer(
        parser=PlainTextParser(), chunker=ParagraphChunker(), embedder=embedder, vector_store=store
    )
    await load_dev_corpus(indexer, CORPUS)
    retriever = Retriever(
        search=VectorSearch(embedder=embedder, vector_store=store), reranker=LexicalReranker()
    )
    return Answerer(retriever=retriever, llm=llm or FakeLLM(), settings=AnsweringSettings())


@pytest.fixture
def signals() -> Signals:
    return Signals()


async def test_an_answer_records_duration_tokens_and_retrieval(signals: Signals) -> None:
    answerer = await make_answerer()
    who = principal()

    async with signals.observer.run(
        QUESTION, principal=who, query_id=None, request_id="req-1", streamed=False
    ) as run:
        answer = await answerer.answer(QUESTION, principal=who, trace=run)
        run.finish(answer)

    [(attributes, duration)] = signals.points("docqa.answer.duration")
    assert attributes == {"outcome": "answered", "streamed": False}
    assert duration.count == 1
    tokens = {point[0]["direction"]: point[1].value for point in signals.points("docqa.llm.tokens")}
    assert tokens["input"] > 0
    assert tokens["output"] > 0
    [(_, sources)] = signals.points("docqa.retrieval.sources")
    assert sources.sum >= 1
    assert signals.points("docqa.answer.time_to_first_token") == []
    assert signals.span_names() == ["answer.retrieve", "llm.generate"]


async def test_the_langfuse_trace_has_ids_and_numbers_but_no_text_by_default(
    signals: Signals,
) -> None:
    answerer = await make_answerer()
    who, query_id = principal(), uuid4()

    async with signals.observer.run(
        QUESTION, principal=who, query_id=query_id, request_id="req-2", streamed=False
    ) as run:
        answer = await answerer.answer(QUESTION, principal=who, trace=run)
        run.finish(answer, answer_id=uuid4())

    [trace] = signals.sink.of("trace-create")
    [retrieval] = signals.sink.of("span-create")
    [generation] = signals.sink.of("generation-create")
    assert trace["id"] == str(query_id)
    assert trace["userId"] == str(who.user_id)
    assert trace["metadata"]["tenant_id"] == str(who.tenant_id)
    assert trace["metadata"]["request_id"] == "req-2"
    assert trace["metadata"]["outcome"] == "answered"
    assert trace["metadata"]["citations"] == len(answer.citations)
    assert "answered" in trace["tags"]
    assert retrieval["traceId"] == generation["traceId"] == str(query_id)
    assert retrieval["output"][0]["chunk_id"]
    assert generation["model"] == "fake-llm"
    assert generation["usage"]["total"] > 0
    assert generation["version"] == "answer_v2"
    everything = str(signals.sink.events)
    assert QUESTION not in everything
    assert "input" not in trace
    assert "output" not in generation


async def test_capture_content_sends_the_question_prompt_and_answer() -> None:
    signals = Signals(capture_content=True)
    answerer = await make_answerer()
    who = principal()

    async with signals.observer.run(
        QUESTION, principal=who, query_id=None, request_id=None, streamed=False
    ) as run:
        answer = await answerer.answer(QUESTION, principal=who, trace=run)
        run.finish(answer)

    [trace] = signals.sink.of("trace-create")
    [generation] = signals.sink.of("generation-create")
    assert trace["input"] == {"question": QUESTION}
    assert trace["output"] == answer.text
    assert [message["role"] for message in generation["input"]] == ["system", "user"]
    assert generation["output"]


async def test_a_streamed_answer_records_time_to_first_token(signals: Signals) -> None:
    answerer = await make_answerer()
    who = principal()

    async with signals.observer.run(
        QUESTION, principal=who, query_id=None, request_id=None, streamed=True
    ) as run:
        async for event in answerer.stream(QUESTION, principal=who, trace=run):
            if isinstance(event, AnswerFinished):
                run.finish(event.answer)
            else:
                assert isinstance(event, AnswerDelta)

    [(_, ttft)] = signals.points("docqa.answer.time_to_first_token")
    assert ttft.count == 1
    [(attributes, _)] = signals.points("docqa.answer.duration")
    assert attributes == {"outcome": "answered", "streamed": True}
    [generation] = signals.sink.of("generation-create")
    started = datetime.fromisoformat(generation["startTime"])
    assert datetime.fromisoformat(generation["completionStartTime"]) >= started


async def test_an_abstention_is_recorded_without_a_generation(signals: Signals) -> None:
    answerer = await make_answerer()
    other = Principal(tenant_id=uuid4(), user_id=uuid4())

    async with signals.observer.run(
        QUESTION, principal=other, query_id=None, request_id=None, streamed=False
    ) as run:
        answer = await answerer.answer(QUESTION, principal=other, trace=run)
        run.finish(answer)

    [(attributes, _)] = signals.points("docqa.answer.duration")
    assert attributes["outcome"] == "abstained"
    assert signals.sink.of("generation-create") == []
    assert signals.span_names() == ["answer.retrieve"]


async def test_a_provider_failure_is_recorded_as_an_error_and_re_raised(signals: Signals) -> None:
    answerer = await make_answerer(FakeLLM(fail_with="timeout"))
    who = principal()

    with pytest.raises(ProviderTimeoutError):
        async with signals.observer.run(
            QUESTION, principal=who, query_id=None, request_id=None, streamed=False
        ) as run:
            await answerer.answer(QUESTION, principal=who, trace=run)

    [(attributes, _)] = signals.points("docqa.answer.duration")
    assert attributes["outcome"] == "error"
    [trace] = signals.sink.of("trace-create")
    assert trace["metadata"]["error"] == ProviderTimeoutError.code
    assert "injected failure" not in str(signals.sink.events)


async def test_a_run_ends_once_even_if_end_is_called_again(signals: Signals) -> None:
    who = principal()

    async with signals.observer.run(
        QUESTION, principal=who, query_id=None, request_id=None, streamed=False
    ) as run:
        run.end()

    assert len(signals.sink.of("trace-create")) == 1
    [(attributes, _)] = signals.points("docqa.answer.duration")
    assert attributes["outcome"] == "incomplete"
