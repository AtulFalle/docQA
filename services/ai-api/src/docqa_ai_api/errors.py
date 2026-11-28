"""Map domain errors to HTTP responses in the shared error envelope.

The body has the same shape as the backend's ``ApiErrorResponse`` (``@docqa/contracts``), so
the backend can pass ai-api errors through unchanged. Server-side errors (5xx) get a generic
message; details stay in the logs.
"""

import math

from fastapi import Request
from fastapi.responses import JSONResponse

from docqa_ai_api.middleware import REQUEST_ID_HEADER
from docqa_ai_api.schemas import ErrorResponse
from docqa_core.domain.errors import (
    ConfigError,
    ConflictError,
    ContextTooLongError,
    DocqaError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
    UnauthenticatedError,
    UnsupportedMediaTypeError,
)
from docqa_core.logging import get_logger

STATUS_BY_ERROR: dict[type[DocqaError], int] = {
    UnsupportedMediaTypeError: 415,
    InvalidInputError: 400,
    UnauthenticatedError: 401,
    PermissionDeniedError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    ContextTooLongError: 422,
    RateLimitedError: 429,
    ProviderTimeoutError: 504,
    ProviderUnavailableError: 503,
    ProviderError: 502,
    ConfigError: 500,
    DocqaError: 500,
}
SERVER_ERROR_MESSAGE = "The AI service could not complete the request."
SERVER_ERROR = 500


def status_for(error: DocqaError) -> int:
    """Return the HTTP status for ``error``, using its closest mapped base class."""
    for cls in type(error).__mro__:
        status = STATUS_BY_ERROR.get(cls)
        if status is not None:
            return status
    return SERVER_ERROR


def envelope_for(exc: DocqaError, request_id: str | None) -> ErrorResponse:
    """Build the error envelope for ``exc``; 5xx errors get a generic message."""
    status = status_for(exc)
    message = exc.message if status < SERVER_ERROR else SERVER_ERROR_MESSAGE
    get_logger(__name__).warning(
        "request.failed", error=exc.code, status=status, retryable=exc.retryable
    )
    return ErrorResponse(status_code=status, error=exc.code, message=message, request_id=request_id)


async def handle_domain_error(request: Request, exc: Exception) -> JSONResponse:
    """Exception handler for ``DocqaError`` registered on the app."""
    if not isinstance(exc, DocqaError):  # registered for DocqaError only
        raise exc
    body = envelope_for(exc, request.headers.get(REQUEST_ID_HEADER))
    status = body.status_code
    headers: dict[str, str] = {}
    if isinstance(exc, RateLimitedError) and exc.retry_after_s is not None:
        headers["Retry-After"] = str(math.ceil(exc.retry_after_s))
    return JSONResponse(
        status_code=status,
        content=body.model_dump(by_alias=True, exclude_none=True),
        headers=headers,
    )
