"""An LLM served by a local Ollama server (``/api/chat``)."""

from collections.abc import AsyncIterator, Mapping

from pydantic import BaseModel, Field, JsonValue

from docqa_core.domain.errors import ProviderUnavailableError
from docqa_core.domain.llm import FinishReason, LLMDelta, LLMRequest, LLMResponse, Usage
from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers.llm import llms
from docqa_core.value_sets import UsageKind

DEFAULT_LLM_MODEL = "llama3.2"
_CHAT_PATH = "/api/chat"
_LABEL = "ollama"
DEFAULT_BASE_URL = "http://localhost:11434"


class _ChatMessage(BaseModel):
    content: str = ""


class _ChatChunk(BaseModel):
    """One ``/api/chat`` reply: the whole answer, or one piece of a stream."""

    model: str = ""
    message: _ChatMessage = Field(default_factory=_ChatMessage)
    done: bool = False
    done_reason: str | None = None
    prompt_eval_count: int = 0
    eval_count: int = 0


@llms.register("ollama")
class OllamaLLM:
    """Generates text with a model pulled into Ollama, for example ``llama3.2``.

    ``connection`` holds ``base_url``, ``timeout_s``, ``max_retries`` and ``max_concurrency``
    (see ``HttpConnection``). ``http`` replaces the connection pool in tests.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_LLM_MODEL,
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
        chunk = await self._http.post(_CHAT_PATH, self._payload(request, stream=False), _ChatChunk)
        return self._response(chunk, chunk.message.content)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMDelta | LLMResponse]:
        """Yield the reply piece by piece, then the full response with usage."""
        pieces: list[str] = []
        payload = self._payload(request, stream=True)
        async for line in self._http.stream_lines(_CHAT_PATH, payload):
            chunk = self._http.parse(_ChatChunk, line, _CHAT_PATH)
            if chunk.message.content:
                pieces.append(chunk.message.content)
                yield LLMDelta(chunk.message.content)
            if chunk.done:
                yield self._response(chunk, "".join(pieces))
                return
        raise ProviderUnavailableError("ollama stream ended before the reply was complete")

    async def aclose(self) -> None:
        """Close the connection pool. Safe to call more than once."""
        await self._http.aclose()

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        options: dict[str, object] = {
            "temperature": request.temperature,
            "num_predict": request.max_output_tokens,
        }
        if request.stop:
            options["stop"] = list(request.stop)
        return {
            "model": self.model,
            "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
            "stream": stream,
            "options": options,
        }

    def _response(self, chunk: _ChatChunk, text: str) -> LLMResponse:
        model = chunk.model or self.model
        finish = FinishReason.LENGTH if chunk.done_reason == "length" else FinishReason.STOP
        return LLMResponse(
            text=text,
            model=model,
            usage=Usage(
                kind=UsageKind.GENERATION,
                provider=_LABEL,
                model=model,
                input_tokens=chunk.prompt_eval_count,
                output_tokens=chunk.eval_count,
            ),
            finish_reason=finish,
        )
