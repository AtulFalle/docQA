"""Build the Langfuse events for one answer: a trace, a retrieval span and a generation.

Ids, counts, scores, model and timings are always sent. The question, prompt and answer text are
sent only when ``capture_content`` is on (local development).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from docqa_ai_api.observability.langfuse import Event, event
from docqa_core.domain.access import Principal
from docqa_core.domain.answers import Answer
from docqa_core.domain.documents import ScoredChunk
from docqa_core.domain.llm import LLMRequest, LLMResponse


@dataclass(frozen=True, slots=True)
class RetrievalRecord:
    """What retrieval returned, and when (wall clock)."""

    found: int
    kept: tuple[ScoredChunk, ...]
    started: datetime
    ended: datetime


@dataclass(frozen=True, slots=True)
class GenerationRecord:
    """One model call, and when (wall clock). ``first_token`` is set when streaming."""

    request: LLMRequest
    response: LLMResponse
    started: datetime
    first_token: datetime | None
    ended: datetime


@dataclass(slots=True)
class AnswerRecord:
    """Everything Langfuse gets for one answer."""

    trace_id: str
    question: str
    principal: Principal
    started: datetime
    streamed: bool
    query_id: UUID | None = None
    request_id: str | None = None
    otel_trace_id: str | None = None
    retrieval: RetrievalRecord | None = None
    generation: GenerationRecord | None = None
    answer: Answer | None = None
    answer_id: UUID | None = None
    outcome: str = "incomplete"
    error: str | None = None
    tags: list[str] = field(default_factory=list)


def answer_events(
    record: AnswerRecord, *, capture_content: bool, release: str, ended: datetime
) -> list[Event]:
    """Return the ingestion events for ``record``, trace first."""
    events = [_trace(record, capture_content=capture_content, release=release, ended=ended)]
    if record.retrieval is not None:
        events.append(_retrieval(record, record.retrieval, capture_content=capture_content))
    if record.generation is not None:
        events.append(_generation(record, record.generation, capture_content=capture_content))
    return events


def _trace(record: AnswerRecord, *, capture_content: bool, release: str, ended: datetime) -> Event:
    answer = record.answer
    metadata: dict[str, Any] = {
        "tenant_id": str(record.principal.tenant_id),
        "request_id": record.request_id,
        "query_id": _str(record.query_id),
        "answer_id": _str(record.answer_id),
        "otel_trace_id": record.otel_trace_id,
        "outcome": record.outcome,
        "error": record.error,
        "streamed": record.streamed,
        "citations": len(answer.citations) if answer else 0,
        "duration_s": round((ended - record.started).total_seconds(), 4),
    }
    body: dict[str, Any] = {
        "id": record.trace_id,
        "timestamp": record.started.isoformat(),
        "name": "answer",
        "userId": str(record.principal.user_id),
        "release": release,
        "version": answer.prompt_version if answer else None,
        "tags": [*record.tags, record.outcome],
        "metadata": _compact(metadata),
    }
    if capture_content:
        body["input"] = {"question": record.question}
        body["output"] = answer.text if answer else None
    return event("trace-create", _compact(body))


def _retrieval(record: AnswerRecord, retrieval: RetrievalRecord, *, capture_content: bool) -> Event:
    body: dict[str, Any] = {
        "id": str(uuid4()),
        "traceId": record.trace_id,
        "name": "retrieval",
        "startTime": retrieval.started.isoformat(),
        "endTime": retrieval.ended.isoformat(),
        "metadata": {"found": retrieval.found, "kept": len(retrieval.kept)},
        "output": [
            {
                "chunk_id": str(source.chunk.id),
                "document_id": str(source.chunk.document_id),
                "score": round(source.score, 4),
            }
            for source in retrieval.kept
        ],
    }
    if capture_content:
        body["input"] = {"question": record.question}
    return event("span-create", body)


def _generation(
    record: AnswerRecord, generation: GenerationRecord, *, capture_content: bool
) -> Event:
    response = generation.response
    usage = response.usage
    body: dict[str, Any] = {
        "id": str(uuid4()),
        "traceId": record.trace_id,
        "name": "llm.generate",
        "startTime": generation.started.isoformat(),
        "endTime": generation.ended.isoformat(),
        "completionStartTime": _iso(generation.first_token),
        "model": response.model,
        "modelParameters": {
            "max_output_tokens": generation.request.max_output_tokens,
            "temperature": generation.request.temperature,
        },
        "usage": {
            "input": usage.input_tokens,
            "output": usage.output_tokens,
            "total": usage.input_tokens + usage.output_tokens,
            "unit": "TOKENS",
        },
        "version": record.answer.prompt_version if record.answer else None,
        "metadata": {"provider": usage.provider, "finish_reason": response.finish_reason.value},
    }
    if capture_content:
        body["input"] = [
            {"role": message.role.value, "content": message.content}
            for message in generation.request.messages
        ]
        body["output"] = response.text
    return event("generation-create", _compact(body))


def _compact(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _str(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
