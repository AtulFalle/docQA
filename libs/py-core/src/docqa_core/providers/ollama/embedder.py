"""An embedding model served by a local Ollama server (``/api/embed``)."""

from collections.abc import Mapping

from pydantic import BaseModel, JsonValue

from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers._remote_embedder import RemoteEmbedder
from docqa_core.providers.retrieval import embedders

DEFAULT_EMBED_MODEL = "nomic-embed-text"
DEFAULT_DIMENSION = 768
DEFAULT_BASE_URL = "http://localhost:11434"
_EMBED_PATH = "/api/embed"
_LABEL = "ollama"


class _EmbedResponse(BaseModel):
    embeddings: list[list[float]]


@embedders.register("ollama")
class OllamaEmbedder(RemoteEmbedder):
    """Embeds text with a model pulled into Ollama.

    The defaults suit ``nomic-embed-text``: 768 dimensions and the task prefixes that model
    expects. Set both prefixes to ``""`` for a model that takes plain text.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_EMBED_MODEL,
        dimension: int = DEFAULT_DIMENSION,
        document_prefix: str = "search_document: ",
        query_prefix: str = "search_query: ",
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

    async def _request(
        self,
        inputs: list[str],
        *,
        documents: bool,  # noqa: ARG002 - Ollama has no request priorities
    ) -> list[list[float]]:
        payload = {"model": self.model, "input": inputs, "truncate": True}
        reply = await self._http.post(_EMBED_PATH, payload, _EmbedResponse)
        return reply.embeddings
