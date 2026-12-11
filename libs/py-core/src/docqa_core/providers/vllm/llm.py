"""An LLM served by vLLM (ADR 0003): ``openai_compat`` plus vLLM's own request fields."""

from collections.abc import AsyncIterator, Mapping

from pydantic import JsonValue

from docqa_core.domain.llm import LLMDelta, LLMRequest, LLMResponse
from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers.llm import llms
from docqa_core.providers.openai_compat.llm import OpenAICompatLLM
from docqa_core.providers.vllm._served import AUTO_MODEL, LABEL, ServedModel

DEFAULT_BASE_URL = "http://localhost:8000/v1"


@llms.register("vllm")
class VLLMLLM(OpenAICompatLLM):
    """Generates text through a vLLM server.

    ``model`` is the served model name, or ``auto`` (the default) to use the one model the server
    serves. It is checked against ``/v1/models`` on the first request, so a typo fails with a
    clear message instead of a 404 per question. ``connection`` is as for ``openai_compat``
    (``base_url`` including ``/v1``; ``api_key`` when vLLM runs with ``--api-key``).

    Each request carries ``cache_salt`` set to its ``cache_scope`` (the tenant), so vLLM's
    automatic prefix cache is only shared within a tenant.
    """

    def __init__(
        self,
        *,
        model: str = AUTO_MODEL,
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model and the server.

        Raises:
            ConfigError: If the connection settings are invalid.
        """
        super().__init__(
            model=model,
            http=http
            or ProviderHttp(
                parse_connection(connection, label=LABEL, default_base_url=DEFAULT_BASE_URL),
                label=LABEL,
            ),
        )
        self._served = ServedModel(self._http, model)

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Return the whole reply at once."""
        await self._resolve()
        return await super().generate(request)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMDelta | LLMResponse]:
        """Yield the reply piece by piece, then the full response."""
        await self._resolve()
        async for event in super().stream(request):
            yield event

    def _payload(self, request: LLMRequest, *, stream: bool) -> dict[str, object]:
        payload = super()._payload(request, stream=stream)
        if request.cache_scope:
            payload["cache_salt"] = request.cache_scope
        return payload

    async def _resolve(self) -> None:
        self.model = await self._served.name()
