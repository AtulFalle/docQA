"""An LLM behind an OpenAI-compatible ``/chat/completions`` endpoint (llama.cpp, vLLM)."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, JsonValue

from docqa_core.domain.errors import ProviderUnavailableError
from docqa_core.domain.llm import FinishReason, LLMDelta, LLMRequest, LLMResponse, Usage
from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers.llm import llms
from docqa_core.value_sets import UsageKind

DEFAULT_MODEL = "default"
DEFAULT_BASE_URL = "http://localhost:8080/v1"
_CHAT_PATH = "/chat/completions"
_LABEL = "openai_compat"
_SSE_DATA = "data:"
_SSE_DONE = "[DONE]"


class _Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0


class _Message(BaseModel):
    content: str | None = None


class _Choice(BaseModel):
    message: _Message = Field(default_factory=_Message)
    finish_reason: str | None = None


class _Completion(BaseModel):
    model: str = ""
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage = Field(default_factory=_Usage)


class _StreamChoice(BaseModel):
    delta: _Message = Field(default_factory=_Message)
    finish_reason: str | None = None


class _StreamChunk(BaseModel):
    model: str = ""
    choices: list[_StreamChoice] = Field(default_factory=list)
    usage: _Usage | None = None


@dataclass(slots=True)
class _StreamState:
    """What a stream has told us so far."""

    pieces: list[str] = field(default_factory=list)
    model: str = ""
    finish_reason: str | None = None
    usage: _Usage = field(default_factory=_Usage)

    def feed(self, chunk: _StreamChunk) -> str:
        """Record one chunk and return its new text (may be empty)."""
        self.model = chunk.model or self.model
        if chunk.usage is not None:
            self.usage = chunk.usage
        text = ""
        for choice in chunk.choices[:1]:
            text = choice.delta.content or ""
            self.finish_reason = choice.finish_reason or self.finish_reason
        if text:
            self.pieces.append(text)
        return text


@llms.register("openai_compat")
class OpenAICompatLLM:
    """Generates text through an OpenAI-compatible server, such as llama.cpp's ``llama-server``.

    ``model`` is the served model name (llama.cpp accepts any; vLLM needs the exact one).
    ``connection`` holds ``base_url`` (including ``/v1``), an optional ``api_key``,
    ``timeout_s``, ``max_retries`` and ``max_concurrency``. ``http`` replaces the pool in tests.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model and the server.

        Raises:
            ConfigError: If the connection settings are invalid.
        """
        self.model = model
        self._http = http or ProviderHttp(
            parse_connection(connection, label=_LABEL, default_base_url=DEFAULT_BASE_URL),
            label=_LABEL,
        )

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Return the whole reply at once."""
        payload = self._payload(request, stream=False)
        reply = await self._http.post(_CHAT_PATH, payload, _Completion)
        choice = reply.choices[0]
        return self._response(
            text=choice.message.content or "",
            model=reply.model,
            finish_reason=choice.finish_reason,
            usage=reply.usage,
        )

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMDelta | LLMResponse]:
        """Yield the reply piece by piece from server-sent events, then the full response."""
        state = _StreamState()
        async for line in self._http.stream_lines(_CHAT_PATH, self._payload(request, stream=True)):
            if not line.startswith(_SSE_DATA):
                continue
            data = line.removeprefix(_SSE_DATA).strip()
            if data == _SSE_DONE:
                break
            text = state.feed(self._http.parse(_StreamChunk, data, _CHAT_PATH))
            if text:
                yield LLMDelta(text)
        else:
            if state.finish_reason is None:
                raise ProviderUnavailableError(
                    f"{self._http.label} stream ended before the reply was complete"
                )
        yield self._response(
            text="".join(state.pieces),
            model=state.model,
            finish_reason=state.finish_reason,
            usage=state.usage,
        )

    async def aclose(self) -> None:
        """Close the connection pool. Safe to call more than once."""
        await self._http.aclose()

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self.model,
            "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
            "max_tokens": request.max_output_tokens,
            "temperature": request.temperature,
            "stream": stream,
        }
        if request.stop:
            payload["stop"] = list(request.stop)
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _response(
        self, *, text: str, model: str, finish_reason: str | None, usage: _Usage
    ) -> LLMResponse:
        served = model or self.model
        finish = FinishReason.LENGTH if finish_reason == "length" else FinishReason.STOP
        return LLMResponse(
            text=text,
            model=served,
            usage=Usage(
                kind=UsageKind.GENERATION,
                provider=self._http.label,
                model=served,
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
            ),
            finish_reason=finish,
        )
