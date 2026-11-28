"""Versioned API routes."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from docqa_ai_api.container import Container
from docqa_ai_api.schemas import ErrorResponse, QueryRequest, QueryResponse, ServiceInfo
from docqa_ai_api.security import get_principal
from docqa_core import __version__
from docqa_core.domain.access import Principal

router = APIRouter(prefix="/v1", tags=["v1"])

QUERY_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "No trusted principal on the request"},
    429: {"model": ErrorResponse, "description": "The model provider is rate limiting"},
    502: {"model": ErrorResponse, "description": "The model provider failed"},
    503: {"model": ErrorResponse, "description": "The model provider is unavailable"},
    504: {"model": ErrorResponse, "description": "The model provider timed out"},
}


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
    answer = await container.answerer.answer(body.question, principal=principal)
    return QueryResponse.from_answer(answer)
