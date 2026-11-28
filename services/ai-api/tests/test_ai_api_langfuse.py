"""The Langfuse sink: batching, basic auth, and never failing or blocking an answer."""

import asyncio
import json
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from docqa_ai_api.observability.langfuse import (
    INGESTION_PATH,
    LangfuseSink,
    NoopSink,
    build_sink,
    event,
)
from docqa_core.config import LangfuseSettings

KEYS = {"public_key": "pk-lf-test", "secret_key": "sk-lf-test"}


class Recorder:
    """An httpx transport that records posted batches and answers with ``status``."""

    def __init__(self, status: int = 207, body: object | None = None) -> None:
        self.batches: list[list[dict[str, Any]]] = []
        self.auth: list[str | None] = []
        self.status = status
        self.body = body if body is not None else {"successes": [], "errors": []}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == INGESTION_PATH
        self.auth.append(request.headers.get("authorization"))
        self.batches.append(json.loads(request.content)["batch"])
        return httpx.Response(self.status, json=self.body)


def sink_for(
    recorder: Recorder, reader: InMemoryMetricReader | None = None, **overrides: object
) -> LangfuseSink:
    values: dict[str, Any] = {
        "enabled": True,
        "host": "http://langfuse.test",
        "flush_interval_s": 60,
        **KEYS,
    }
    values.update(overrides)
    meter = MeterProvider(metric_readers=[reader or InMemoryMetricReader()]).get_meter("test")
    return LangfuseSink(
        LangfuseSettings.model_validate(values),
        transport=httpx.MockTransport(recorder),
        dropped=meter.create_counter("docqa.langfuse.events.dropped"),
    )


def dropped(reader: InMemoryMetricReader) -> dict[str, int]:
    data = reader.get_metrics_data()
    counts: dict[str, int] = {}
    if data is None:
        return counts
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                for point in metric.data.data_points:
                    reason = str(point.attributes.get("reason")) if point.attributes else ""
                    counts[reason] = counts.get(reason, 0) + int(point.value)
    return counts


def events(count: int) -> list[dict[str, Any]]:
    return [event("trace-create", {"id": f"t{i}", "name": "answer"}) for i in range(count)]


async def test_events_are_posted_in_batches_with_basic_auth() -> None:
    recorder = Recorder()
    sink = sink_for(recorder, batch_size=2)

    sink.emit(events(5))
    await sink.aclose()

    assert [len(batch) for batch in recorder.batches] == [2, 2, 1]
    assert [item["body"]["id"] for batch in recorder.batches for item in batch] == [
        "t0",
        "t1",
        "t2",
        "t3",
        "t4",
    ]
    assert all(auth and auth.startswith("Basic ") for auth in recorder.auth)
    assert sink.pending == 0


async def test_a_full_batch_is_sent_without_waiting_for_the_interval() -> None:
    recorder = Recorder()
    sink = sink_for(recorder, batch_size=3)

    sink.emit(events(3))
    for _ in range(50):
        if recorder.batches:
            break
        await asyncio.sleep(0.01)

    assert [len(batch) for batch in recorder.batches] == [3]
    await sink.aclose()


async def test_a_failed_post_is_dropped_and_counted_not_raised() -> None:
    reader = InMemoryMetricReader()
    sink = sink_for(Recorder(status=500), reader)

    sink.emit(events(2))
    await sink.aclose()

    assert dropped(reader) == {"post_failed": 2}


async def test_events_langfuse_rejects_are_counted() -> None:
    reader = InMemoryMetricReader()
    body = {"successes": [{"id": "a"}], "errors": [{"id": "b", "status": 400}]}
    sink = sink_for(Recorder(status=207, body=body), reader)

    sink.emit(events(2))
    await sink.aclose()

    assert dropped(reader) == {"rejected": 1}


async def test_a_full_queue_drops_the_oldest_events() -> None:
    reader = InMemoryMetricReader()
    recorder = Recorder()
    sink = sink_for(recorder, reader, max_queue=3, batch_size=10)

    sink.emit(events(5))
    assert sink.pending == 3
    await sink.aclose()

    assert [item["body"]["id"] for item in recorder.batches[0]] == ["t2", "t3", "t4"]
    assert dropped(reader) == {"queue_full": 2}


async def test_events_after_close_are_dropped() -> None:
    reader = InMemoryMetricReader()
    recorder = Recorder()
    sink = sink_for(recorder, reader)
    await sink.aclose()

    sink.emit(events(1))

    assert recorder.batches == []
    assert dropped(reader) == {"closed": 1}


async def test_the_interval_flushes_a_partial_batch() -> None:
    recorder = Recorder()
    sink = sink_for(recorder, batch_size=50, flush_interval_s=0.05)

    sink.emit(events(1))
    for _ in range(50):
        if recorder.batches:
            break
        await asyncio.sleep(0.02)

    assert [len(batch) for batch in recorder.batches] == [1]
    await sink.aclose()


@pytest.mark.parametrize(("enabled", "kind"), [(False, NoopSink), (True, LangfuseSink)])
async def test_build_sink_follows_the_setting(enabled: bool, kind: type) -> None:
    settings = LangfuseSettings(enabled=enabled, **KEYS)  # type: ignore[arg-type]

    sink = build_sink(settings)

    assert isinstance(sink, kind)
    await sink.aclose()


async def test_the_noop_sink_accepts_and_drops_events() -> None:
    sink = NoopSink()

    sink.emit(events(3))

    await sink.aclose()


def test_event_wraps_a_body_with_an_id_type_and_timestamp() -> None:
    wrapped = event("span-create", {"id": "s1"})

    assert wrapped["type"] == "span-create"
    assert wrapped["body"] == {"id": "s1"}
    assert wrapped["id"]
    assert str(wrapped["timestamp"]).endswith("+00:00")
