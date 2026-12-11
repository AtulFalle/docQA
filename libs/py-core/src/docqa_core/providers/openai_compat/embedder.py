"""An embedding model behind an OpenAI-compatible ``/embeddings`` endpoint (llama.cpp, vLLM)."""

from collections.abc import Mapping

from pydantic import BaseModel, JsonValue

from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers._remote_embedder import RemoteEmbedder
from docqa_core.providers.retrieval import embedders

DEFAULT_MODEL = "default"
DEFAULT_DIMENSION = 768
DEFAULT_BASE_URL = "http://localhost:8081/v1"
_EMBED_PATH = "/embeddings"
_LABEL = "openai_compat"


class _Embedding(BaseModel):
    index: int = 0
    embedding: list[float]


class _EmbeddingResponse(BaseModel):
    data: list[_Embedding]


@embedders.register("openai_compat")
class OpenAICompatEmbedder(RemoteEmbedder):
    """Embeds text through an OpenAI-compatible server.

    For llama.cpp, start ``llama-server`` with ``--embeddings`` (usually its own instance and
    port). Set ``dimension`` to the model's vector size, and the prefixes if the model expects
    task prefixes (``nomic-embed-text``: ``"search_document: "`` and ``"search_query: "``).
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        dimension: int = DEFAULT_DIMENSION,
        document_prefix: str = "",
        query_prefix: str = "",
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model, vector size and server.

        Raises:
            ConfigError: If ``dimension`` is out of range or the connection settings are invalid.
        """
        super().__init__(
            model=model,
            dimension=dimension,
            prefixes=(document_prefix, query_prefix),
            http=http
            or ProviderHttp(
                parse_connection(connection, label=_LABEL, default_base_url=DEFAULT_BASE_URL),
                label=_LABEL,
            ),
        )

    async def _request(self, inputs: list[str], *, documents: bool) -> list[list[float]]:
        payload = self._payload(inputs, documents=documents)
        reply = await self._http.post(_EMBED_PATH, payload, _EmbeddingResponse)
        return [item.embedding for item in sorted(reply.data, key=lambda item: item.index)]

    def _payload(
        self,
        inputs: list[str],
        *,
        documents: bool,  # noqa: ARG002 - the vllm embedder sets a priority from it
    ) -> dict[str, object]:
        return {"model": self.model, "input": inputs, "encoding_format": "float"}
