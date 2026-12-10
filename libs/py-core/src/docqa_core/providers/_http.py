"""HTTP plumbing shared by model-server providers: timeouts, bounded retries, error mapping.

Used by the Ollama and OpenAI-compatible (llama.cpp, vLLM) adapters. Retries cover only
retryable failures (unreachable server, 5xx, 429, timeouts), with jittered exponential backoff.
A concurrency limit keeps one service from flooding a model server. Streams are not retried
once they start, because part of the reply was already handed out.
"""

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, ValidationError

from docqa_core.domain.errors import (
    ConfigError,
    ContextTooLongError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
)

_CONNECT_TIMEOUT_S = 5.0
_BACKOFF_BASE_S = 0.5
_BACKOFF_CAP_S = 8.0
_ERROR_PREVIEW_CHARS = 200
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_NOT_FOUND = 404
_HTTP_TOO_MANY = 429
_HTTP_SERVER_ERROR = 500


class HttpConnection(BaseModel):
    """Where a model server is and how hard to try. Built from a provider's ``connection``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(min_length=1)
    api_key: SecretStr | None = None
    timeout_s: float = Field(default=120.0, gt=0, le=3600)
    max_retries: int = Field(default=2, ge=0, le=10)
    max_concurrency: int = Field(default=4, ge=1, le=256)


class _ErrorObject(BaseModel):
    message: str = ""


class _ErrorBody(BaseModel):
    """Ollama sends ``{"error": "text"}``; OpenAI-style servers send ``{"error": {...}}``."""

    error: str | _ErrorObject = ""


def parse_connection(
    raw: Mapping[str, JsonValue] | None, *, label: str, default_base_url: str
) -> HttpConnection:
    """Validate a provider's ``connection`` parameter from config.

    Raises:
        ConfigError: If a field is unknown or out of range.
    """
    values = {"base_url": default_base_url, **(raw or {})}
    try:
        return HttpConnection.model_validate(values)
    except ValidationError as exc:
        raise ConfigError(f"{label} connection settings are invalid: {exc}") from exc


class ProviderHttp:
    """One connection pool to one model server."""

    def __init__(
        self,
        connection: HttpConnection,
        *,
        label: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Open a pool to ``connection.base_url``. ``transport`` replaces the network in tests.

        ``label`` names the server kind (``"ollama"``) in error messages.
        """
        self.label = label
        self.base_url = connection.base_url
        self._max_retries = connection.max_retries
        self._slots = asyncio.Semaphore(connection.max_concurrency)
        headers: dict[str, str] = {}
        if connection.api_key is not None:
            headers["Authorization"] = f"Bearer {connection.api_key.get_secret_value()}"
        self._client = httpx.AsyncClient(
            base_url=connection.base_url,
            headers=headers,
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
        return await self._with_retries(lambda: self._send_once("POST", path, schema, payload))

    async def get[M: BaseModel](self, path: str, schema: type[M]) -> M:
        """GET ``path`` and parse the reply as ``schema``, retrying retryable failures.

        Raises:
            ProviderError: A subclass saying what went wrong and whether it is retryable.
        """
        return await self._with_retries(lambda: self._send_once("GET", path, schema))

    async def stream_lines(self, path: str, payload: Mapping[str, object]) -> AsyncIterator[str]:
        """POST ``payload`` and yield each non-empty line of the streamed reply.

        Raises:
            ProviderError: A subclass saying what went wrong. Never retried.
        """
        async with self._slots:
            try:
                async with self._client.stream("POST", path, json=dict(payload)) as response:
                    if response.is_error:
                        await response.aread()
                        raise_for_status(response, label=self.label)
                    async for line in response.aiter_lines():
                        if line.strip():
                            yield line
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"{self.label} {path} timed out") from exc
            except httpx.TransportError as exc:
                raise self._unreachable(exc) from exc

    def parse[M: BaseModel](self, schema: type[M], raw: bytes | str, path: str) -> M:
        """Parse one reply body as ``schema``.

        Raises:
            ProviderError: If the body does not match (not retryable).
        """
        try:
            return schema.model_validate_json(raw)
        except ValidationError as exc:
            raise ProviderError(
                f"{self.label} {path} returned an unexpected body ({exc.error_count()} problem(s))"
            ) from exc

    async def aclose(self) -> None:
        """Close the pool. Safe to call more than once."""
        await self._client.aclose()

    async def _with_retries[M: BaseModel](self, send: Callable[[], Awaitable[M]]) -> M:
        attempt = 0
        while True:
            try:
                return await send()
            except ProviderError as exc:
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                await asyncio.sleep(_backoff_s(attempt, exc))
                attempt += 1

    async def _send_once[M: BaseModel](
        self,
        method: str,
        path: str,
        schema: type[M],
        payload: Mapping[str, object] | None = None,
    ) -> M:
        body = dict(payload) if payload is not None else None
        async with self._slots:
            try:
                response = await self._client.request(method, path, json=body)
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"{self.label} {path} timed out") from exc
            except httpx.TransportError as exc:
                raise self._unreachable(exc) from exc
        raise_for_status(response, label=self.label)
        return self.parse(schema, response.content, path)

    def _unreachable(self, exc: httpx.TransportError) -> ProviderUnavailableError:
        return ProviderUnavailableError(f"{self.label} at {self.base_url} is unreachable: {exc}")


def raise_for_status(response: httpx.Response, *, label: str) -> None:
    """Map a model server's error response to the matching ``ProviderError``.

    Raises:
        ProviderError: For any non-2xx response.
    """
    if response.is_success:
        return
    status = response.status_code
    detail = _error_detail(response)
    if status in {_HTTP_UNAUTHORIZED, _HTTP_FORBIDDEN}:
        raise ProviderError(f"{label} rejected the credentials ({status}): {detail}")
    if status == _HTTP_NOT_FOUND:
        raise ProviderUnavailableError(
            f"{label}: {detail} (is the model or endpoint available on the server?)",
            retryable=False,
        )
    if status == _HTTP_TOO_MANY:
        raise RateLimitedError(f"{label}: {detail}", retry_after_s=_retry_after_s(response))
    if status >= _HTTP_SERVER_ERROR:
        raise ProviderUnavailableError(f"{label} server error {status}: {detail}")
    if "context" in detail.lower():
        raise ContextTooLongError(f"{label}: {detail}")
    raise ProviderError(f"{label} rejected the request ({status}): {detail}")


def _error_detail(response: httpx.Response) -> str:
    try:
        error = _ErrorBody.model_validate_json(response.content).error
        detail = error if isinstance(error, str) else error.message
    except ValidationError:
        detail = response.text
    return (detail.strip() or response.reason_phrase)[:_ERROR_PREVIEW_CHARS]


def _retry_after_s(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _backoff_s(attempt: int, exc: ProviderError) -> float:
    if isinstance(exc, RateLimitedError) and exc.retry_after_s is not None:
        return min(exc.retry_after_s, _BACKOFF_CAP_S)
    ceiling = min(_BACKOFF_BASE_S * 2.0**attempt, _BACKOFF_CAP_S)
    return ceiling * random.uniform(0.5, 1.0)  # noqa: S311  # backoff jitter, not security
