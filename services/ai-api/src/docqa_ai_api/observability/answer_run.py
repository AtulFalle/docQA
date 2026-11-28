"""Observe one answer: metrics, OpenTelemetry spans and a Langfuse trace.

``async with observer.run(...) as run`` observes one answer. The answerer reports retrieval and
generation to it (it is an ``AnswerTrace``); the route reports the outcome with ``finish`` or
``fail``. When the block exits, the run records the answer duration and hands the Langfuse events
to the sink, so the caller never waits for Langfuse. Exceptions are recorded, never swallowed.

The Langfuse trace id is the backend's ``query_id`` when there is one, so feedback on a query can
be attached to its trace later without a lookup.
"""

import asyncio
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from types import TracebackType
from uuid import UUID, uuid4

from opentelemetry import trace
from opentelemetry.trace import Tracer

from docqa_ai_api.observability.answer_events import (
    AnswerRecord,
    GenerationRecord,
    RetrievalRecord,
    answer_events,
)
from docqa_ai_api.observability.langfuse import EventSink
from docqa_ai_api.observability.metrics import AnswerMetrics
from docqa_core import __version__
from docqa_core.domain.access import Principal
from docqa_core.domain.answers import Answer
from docqa_core.domain.documents import ScoredChunk
from docqa_core.domain.errors import DocqaError
from docqa_core.domain.llm import LLMRequest, LLMResponse
from docqa_core.telemetry import get_tracer

OUTCOME_ANSWERED = "answered"
OUTCOME_ABSTAINED = "abstained"
OUTCOME_ERROR = "error"
OUTCOME_CANCELLED = "cancelled"


class AnswerRun:
    """The observation of one answer. Implements ``AnswerTrace``."""

    def __init__(self, observer: "AnswerObserver", record: AnswerRecord) -> None:
        """Start the clock for ``record``."""
        self._observer = observer
        self.record = record
        self._perf0 = time.perf_counter()
        self._ended = False

    @property
    def trace_id(self) -> str:
        """The Langfuse trace id of this answer."""
        return self.record.trace_id

    def retrieved(
        self,
        found: Sequence[ScoredChunk],
        kept: Sequence[ScoredChunk],
        *,
        started: float,
        ended: float,
    ) -> None:
        """Record retrieval: duration, sources kept, a span and the Langfuse span."""
        metrics = self._observer.metrics
        metrics.retrieval_duration.record(ended - started)
        metrics.sources.record(len(kept))
        self._span(
            "answer.retrieve",
            started,
            ended,
            {"chunk_count": len(found), "kept_count": len(kept)},
        )
        self.record.retrieval = RetrievalRecord(
            found=len(found), kept=tuple(kept), started=self._wall(started), ended=self._wall(ended)
        )

    def generated(
        self,
        request: LLMRequest,
        response: LLMResponse,
        *,
        started: float,
        first_token: float | None,
        ended: float,
    ) -> None:
        """Record the model call: duration, tokens, time to first token, a span, a generation."""
        metrics = self._observer.metrics
        model = {"model": response.model}
        metrics.llm_duration.record(ended - started, model)
        metrics.llm_tokens.add(response.usage.input_tokens, {**model, "direction": "input"})
        metrics.llm_tokens.add(response.usage.output_tokens, {**model, "direction": "output"})
        if first_token is not None:
            metrics.time_to_first_token.record(first_token - self._perf0)
        self._span(
            "llm.generate",
            started,
            ended,
            {
                "model": response.model,
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            },
        )
        self.record.generation = GenerationRecord(
            request=request,
            response=response,
            started=self._wall(started),
            first_token=self._wall(first_token) if first_token is not None else None,
            ended=self._wall(ended),
        )

    def finish(self, answer: Answer, *, answer_id: UUID | None = None) -> None:
        """The answer is done (and stored, when ``answer_id`` is set)."""
        self.record.answer = answer
        self.record.answer_id = answer_id
        self.record.outcome = OUTCOME_ABSTAINED if answer.abstained else OUTCOME_ANSWERED

    def fail(self, error: BaseException) -> None:
        """Answering failed with ``error``. Only the error code is kept, never its message."""
        self.record.outcome = OUTCOME_ERROR
        self.record.error = error.code if isinstance(error, DocqaError) else type(error).__name__

    async def __aenter__(self) -> "AnswerRun":
        """Start observing."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """End the run. A cancellation or an exception ends it as such; neither is swallowed."""
        if isinstance(exc, asyncio.CancelledError | GeneratorExit):
            self.record.outcome = OUTCOME_CANCELLED
        elif isinstance(exc, Exception):
            self.fail(exc)
        self.end()

    def end(self) -> None:
        """Record the answer duration and send the Langfuse events. Runs once."""
        if self._ended:
            return
        self._ended = True
        now = time.perf_counter()
        self._observer.metrics.duration.record(
            now - self._perf0,
            {"outcome": self.record.outcome, "streamed": self.record.streamed},
        )
        self._observer.sink.emit(
            answer_events(
                self.record,
                capture_content=self._observer.capture_content,
                release=__version__,
                ended=self._wall(now),
            )
        )

    def _wall(self, perf: float) -> datetime:
        return self.record.started + timedelta(seconds=perf - self._perf0)

    def _span(
        self, name: str, started: float, ended: float, attributes: dict[str, str | int]
    ) -> None:
        span = self._observer.tracer.start_span(
            name, start_time=_ns(self._wall(started)), attributes=attributes
        )
        span.end(end_time=_ns(self._wall(ended)))


class AnswerObserver:
    """Opens an ``AnswerRun`` per answer and owns where its signals go."""

    def __init__(
        self,
        *,
        sink: EventSink,
        metrics: AnswerMetrics,
        capture_content: bool,
        environment: str,
        tracer: Tracer | None = None,
    ) -> None:
        """Send Langfuse events to ``sink`` and record into ``metrics``."""
        self.sink = sink
        self.metrics = metrics
        self.capture_content = capture_content
        self.environment = environment
        self.tracer = tracer if tracer is not None else get_tracer(__name__)

    def run(
        self,
        question: str,
        *,
        principal: Principal,
        query_id: UUID | None,
        request_id: str | None,
        streamed: bool,
    ) -> AnswerRun:
        """Return the run for one answer; use it with ``async with``."""
        return AnswerRun(
            self,
            AnswerRecord(
                trace_id=str(query_id) if query_id is not None else str(uuid4()),
                question=question,
                principal=principal,
                started=datetime.now(UTC),
                streamed=streamed,
                query_id=query_id,
                request_id=request_id,
                otel_trace_id=_current_trace_id(),
                tags=[self.environment, "streamed" if streamed else "sync"],
            ),
        )

    async def aclose(self) -> None:
        """Send queued Langfuse events and stop the sink."""
        await self.sink.aclose()


def _current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else None


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000_000)
