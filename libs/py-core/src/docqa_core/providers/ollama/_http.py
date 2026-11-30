"""HTTP plumbing shared by the Ollama providers: timeouts, bounded retries, error mapping.

Retries cover only retryable failures (unreachable server, 5xx, 429, timeouts), with jittered
exponential backoff. A concurrency limit keeps one service from flooding a local model server.
Streams are not retried once they start, because part of the reply was already handed out.
"""

import asyncio
import random
from collections.abc import AsyncIterator, Mapping

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from docqa_core.domain.errors import (
    ConfigError,
    ContextTooLongError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
)

DEFAULT_BASE_URL = "http://localhost:11434"
_CONNECT_TIMEOUT_S = 5.0
_BACKOFF_BASE_S = 0.5
_BACKOFF_CAP_S = 8.0
_ERROR_PREVIEW_CHARS = 200
_HTTP_NOT_FOUND = 404
_HTTP_TOO_MANY = 429
_HTTP_SERVER_ERROR = 500


class OllamaConnection(BaseModel):
    """Where the Ollama server is and how hard to try. Built from the ``connection`` param."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(default=DEFAULT_BASE_URL, min_length=1)
    timeout_s: float = Field(default=120.0, gt=0, le=3600)
    max_retries: int = Field(default=2, ge=0, le=10)
    max_concurrency: int = Field(default=4, ge=1, le=256)


class _ErrorBody(BaseModel):
    error: str = ""


def parse_connection(raw: Mapping[str, JsonValue] | None) -> OllamaConnection:
    """Validate the ``connection`` parameter from config.

    Raises:
        ConfigError: If a field is unknown or out of range.
    """
    try:
        return OllamaConnection.model_validate(dict(raw or {}))
    except ValidationError as exc:
        raise ConfigError(f"ollama connection settings are invalid: {exc}") from exc


class OllamaHttp:
    """One connection pool to an Ollama server."""

    def __init__(
        self,
        connection: OllamaConnection,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Open a pool to ``connection.base_url``. ``transport`` replaces the network in tests."""
        self.base_url = connection.base_url
        self._max_retries = connection.max_retries
        self._slots = asyncio.Semaphore(connection.max_concurrency)
        self._client = httpx.AsyncClient(
            base_url=connection.base_url,
            timeout=httpx.Timeout(connection.timeout_s, connect=_CONNECT_TIMEOUT_S),
            transport=transport,
        )

    async def post[M: BaseModel](
        self, path: str, payload: Mapping[str, object], schema: type[M]
    ) -> M:
        """POST ``payload`` and parse the reply as ``schema``, retrying retryable failures.

        Raises:
            ProviderError: A subclass saying what went wrong and whether it is retryable.
        """
        attempt = 0
        while True:
            try:
                return await self._post_once(path, payload, schema)
            except ProviderError as exc:
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                await asyncio.sleep(_backoff_s(attempt, exc))
                attempt += 1

    async def stream[M: BaseModel](
        self, path: str, payload: Mapping[str, object], schema: type[M]
    ) -> AsyncIterator[M]:
        """POST ``payload`` and yield each newline-delimited JSON object as ``schema``.

        Raises:
            ProviderError: A subclass saying what went wrong. Never retried.
        """
        async with self._slots:
            try:
                async with self._client.stream("POST", path, json=dict(payload)) as response:
                    if response.is_error:
                        await response.aread()
                        raise_for_status(response)
                    async for line in response.aiter_lines():
                        if line.strip():
                            yield _parse(schema, line, path)
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"ollama {path} timed out") from exc
            except httpx.TransportError as exc:
                raise self._unreachable(exc) from exc

    async def aclose(self) -> None:
        """Close the pool. Safe to call more than once."""
        await self._client.aclose()

    async def _post_once[M: BaseModel](
        self, path: str, payload: Mapping[str, object], schema: type[M]
    ) -> M:
        async with self._slots:
            try:
                response = await self._client.post(path, json=dict(payload))
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"ollama {path} timed out") from exc
            except httpx.TransportError as exc:
                raise self._unreachable(exc) from exc
        raise_for_status(response)
        return _parse(schema, response.content, path)

    def _unreachable(self, exc: httpx.TransportError) -> ProviderUnavailableError:
        return ProviderUnavailableError(f"ollama at {self.base_url} is unreachable: {exc}")


def raise_for_status(response: httpx.Response) -> None:
    """Map an Ollama error response to the matching ``ProviderError``.

    Raises:
        ProviderError: For any non-2xx response.
    """
    if response.is_success:
        return
    status = response.status_code
    detail = _error_detail(response)
    if status == _HTTP_NOT_FOUND:
        raise ProviderUnavailableError(
            f"ollama: {detail} (pull the model with `ollama pull <model>`)", retryable=False
        )
    if status == _HTTP_TOO_MANY:
        raise RateLimitedError(f"ollama: {detail}", retry_after_s=_retry_after_s(response))
    if status >= _HTTP_SERVER_ERROR:
        raise ProviderUnavailableError(f"ollama server error {status}: {detail}")
    if "context" in detail.lower():
        raise ContextTooLongError(f"ollama: {detail}")
    raise ProviderError(f"ollama rejected the request ({status}): {detail}")


def _error_detail(response: httpx.Response) -> str:
    try:
        detail = _ErrorBody.model_validate_json(response.content).error
    except ValidationError:
        detail = response.text
    return (detail.strip() or response.reason_phrase)[:_ERROR_PREVIEW_CHARS]


def _retry_after_s(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _parse[M: BaseModel](schema: type[M], raw: bytes | str, path: str) -> M:
    try:
        return schema.model_validate_json(raw)
    except ValidationError as exc:
        raise ProviderError(
            f"ollama {path} returned an unexpected body ({exc.error_count()} problem(s))"
        ) from exc


def _backoff_s(attempt: int, exc: ProviderError) -> float:
    if isinstance(exc, RateLimitedError) and exc.retry_after_s is not None:
        return min(exc.retry_after_s, _BACKOFF_CAP_S)
    ceiling = min(_BACKOFF_BASE_S * 2.0**attempt, _BACKOFF_CAP_S)
    return ceiling * random.uniform(0.5, 1.0)  # noqa: S311  # backoff jitter, not security
