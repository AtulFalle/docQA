"""Request and response bodies of the ai-api. They define its OpenAPI contract with the backend."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from docqa_core.domain.answers import Answer, Citation

MAX_QUESTION_CHARS = 2000


class LivenessResponse(BaseModel):
    """The process is up."""

    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    """Whether the service can take traffic; `checks` lists failed dependencies."""

    status: Literal["ready", "unavailable"]
    checks: dict[str, Literal["error"]] | None = Field(
        default=None, description="Present when not ready, e.g. {'database': 'error'}."
    )


class ServiceInfo(BaseModel):
    """Service name, version and environment."""

    service: str
    version: str
    env: str


class QueryRequest(BaseModel):
    """A question to answer from the documents the caller may read."""

    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_CHARS)
    ]
    query_id: UUID | None = Field(
        default=None,
        description=(
            "The backend's queries row for this question. When set, the answer, its citations"
            " and usage are stored for it (ADR 0006 §4.2)."
        ),
    )


class CitationResponse(BaseModel):
    """One source of the answer. ``ordinal`` is the number used as ``[n]`` in the answer text."""

    ordinal: int
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    page_start: int | None = None
    page_end: int | None = None
    quote: str | None = Field(default=None, description="Start of the cited chunk's text.")
    score: float | None = None

    @classmethod
    def from_citation(cls, citation: Citation) -> Self:
        """Build the response model from a domain citation."""
        return cls(
            ordinal=citation.ordinal,
            chunk_id=citation.chunk_id,
            document_id=citation.document_id,
            document_version_id=citation.document_version_id,
            page_start=citation.page_start,
            page_end=citation.page_end,
            quote=citation.quote,
            score=citation.score,
        )


class QueryResponse(BaseModel):
    """The answer with its citations, or an abstention when the documents do not answer it."""

    answer: str
    abstained: bool
    citations: list[CitationResponse]
    model: str = Field(description="Model that wrote the answer; 'none' when it abstained early.")
    prompt_version: str
    answer_id: UUID | None = Field(
        default=None, description="Id of the stored answer, when the request had a query_id."
    )

    @classmethod
    def from_answer(cls, answer: Answer, *, answer_id: UUID | None = None) -> Self:
        """Build the response model from a domain answer."""
        return cls(
            answer=answer.text,
            abstained=answer.abstained,
            citations=[CitationResponse.from_citation(c) for c in answer.citations],
            model=answer.model,
            prompt_version=answer.prompt_version,
            answer_id=answer_id,
        )


class AnswerDeltaEvent(BaseModel):
    """Data of a ``delta`` stream event: raw model text, citation markers not yet checked."""

    text: str


class ErrorResponse(BaseModel):
    """Error envelope, the same shape as the backend's ``ApiErrorResponse``."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    status_code: int
    error: str = Field(description="Stable error code, for example 'unauthenticated'.")
    message: str
    request_id: str | None = None
