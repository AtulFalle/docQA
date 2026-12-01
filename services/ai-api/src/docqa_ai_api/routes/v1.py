"""Versioned API routes."""

from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from docqa_ai_api.container import Container
from docqa_ai_api.errors import envelope_for
from docqa_ai_api.middleware import REQUEST_ID_HEADER
from docqa_ai_api.observability import AnswerRun
from docqa_ai_api.schemas import (
    AnswerDeltaEvent,
    ErrorResponse,
    QueryRequest,
    QueryResponse,
    ServiceInfo,
)
from docqa_ai_api.security import get_principal
from docqa_ai_api.services.answer_store import AnswerStore
from docqa_ai_api.services.answering import AnswerDelta
from docqa_core import __version__
from docqa_core.domain.access import Principal
from docqa_core.domain.answers import Answer
from docqa_core.domain.errors import DocqaError

router = APIRouter(prefix="/v1", tags=["v1"])

QUERY_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {
        "model": ErrorResponse,
        "description": "The question is empty or looks like an injection",
    },
    401: {"model": ErrorResponse, "description": "No trusted principal on the request"},
    404: {"model": ErrorResponse, "description": "query_id is not a query of this user"},
    429: {"model": ErrorResponse, "description": "The model provider is rate limiting"},
    502: {"model": ErrorResponse, "description": "The model provider failed"},
    503: {"model": ErrorResponse, "description": "The model provider is unavailable"},
    504: {"model": ErrorResponse, "description": "The model provider timed out"},
}
STREAM_DESCRIPTION = (
    "Server-sent events. `delta` (AnswerDeltaEvent) carries raw model text as it is written;"
    " `done` (QueryResponse) carries the checked answer and ends the stream; `error`"
    " (ErrorResponse) ends the stream when answering fails after it started."
)
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.get("/info", summary="Service info")
async def info(request: Request) -> ServiceInfo:
    """Return service name, version and environment."""
    settings = request.app.state.settings
    return ServiceInfo(service=settings.service_name, version=__version__, env=settings.env)


@router.post("/query", summary="Answer a question with citations", responses=QUERY_ERRORS)
async def query(
    body: QueryRequest,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
) -> QueryResponse:
    """Answer from the documents the principal may read, citing them, or abstain."""
    container: Container = request.app.state.container
    async with _observe(request, body, principal, streamed=False) as run:
        answer = await container.answerer.answer(body.question, principal=principal, trace=run)
        answer_id = await _store(request, answer, principal, body.query_id)
        run.finish(answer, answer_id=answer_id)
        return QueryResponse.from_answer(answer, answer_id=answer_id)


@router.post(
    "/query/stream",
    summary="Answer a question with citations, streamed as server-sent events",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": STREAM_DESCRIPTION},
        **QUERY_ERRORS,
    },
)
async def query_stream(
    body: QueryRequest,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
) -> StreamingResponse:
    """Stream the answer: ``delta`` events while the model writes, then ``done`` or ``error``."""
    events = _answer_events(request, body, principal)
    return StreamingResponse(events, media_type="text/event-stream", headers=STREAM_HEADERS)


async def _answer_events(
    request: Request, body: QueryRequest, principal: Principal
) -> AsyncIterator[str]:
    container: Container = request.app.state.container
    async with _observe(request, body, principal, streamed=True) as run:
        try:
            async for event in container.answerer.stream(
                body.question, principal=principal, trace=run
            ):
                if isinstance(event, AnswerDelta):
                    yield sse("delta", AnswerDeltaEvent(text=event.text))
                    continue
                answer_id = await _store(request, event.answer, principal, body.query_id)
                run.finish(event.answer, answer_id=answer_id)
                yield sse("done", QueryResponse.from_answer(event.answer, answer_id=answer_id))
        except DocqaError as exc:
            # Headers are already sent, so the failure travels as the last event of the stream.
            run.fail(exc)
            yield sse("error", envelope_for(exc, request.headers.get(REQUEST_ID_HEADER)))


def _observe(
    request: Request, body: QueryRequest, principal: Principal, *, streamed: bool
) -> AnswerRun:
    container: Container = request.app.state.container
    return container.observer.run(
        body.question,
        principal=principal,
        query_id=body.query_id,
        request_id=request.headers.get(REQUEST_ID_HEADER),
        streamed=streamed,
    )


def sse(event: str, data: BaseModel) -> str:
    """Format one server-sent event with a JSON payload."""
    payload = data.model_dump_json(by_alias=True, exclude_none=True)
    return f"event: {event}\ndata: {payload}\n\n"


async def _store(
    request: Request, answer: Answer, principal: Principal, query_id: UUID | None
) -> UUID | None:
    if query_id is None:
        return None
    store = AnswerStore(request.app.state.engine)
    return await store.save(
        answer,
        principal=principal,
        query_id=query_id,
        request_id=request.headers.get(REQUEST_ID_HEADER),
    )
