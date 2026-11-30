"""An embedding model served by a local Ollama server (``/api/embed``)."""

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, JsonValue

from docqa_core.domain.errors import ConfigError, ProviderError
from docqa_core.providers.ollama._http import OllamaHttp, parse_connection
from docqa_core.providers.retrieval import embedders

DEFAULT_EMBED_MODEL = "nomic-embed-text"
DEFAULT_DIMENSION = 768
_EMBED_PATH = "/api/embed"
_BATCH_SIZE = 32
_MAX_DIMENSION = 8192


class _EmbedResponse(BaseModel):
    embeddings: list[list[float]]


@embedders.register("ollama")
class OllamaEmbedder:
    """Embeds text with a model pulled into Ollama.

    The defaults suit ``nomic-embed-text``: 768 dimensions and the task prefixes that model
    expects. Set both prefixes to ``""`` for a model that takes plain text. ``dimension`` is the
    vector size the index is created with; a model that returns another size fails loudly.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_EMBED_MODEL,
        dimension: int = DEFAULT_DIMENSION,
        document_prefix: str = "search_document: ",
        query_prefix: str = "search_query: ",
        connection: Mapping[str, JsonValue] | None = None,
        http: OllamaHttp | None = None,
    ) -> None:
        """Configure the model, vector size and server.

        Raises:
            ConfigError: If ``dimension`` is out of range or the connection settings are invalid.
        """
        if not 1 <= dimension <= _MAX_DIMENSION:
            raise ConfigError(f"ollama embedder: dimension must be between 1 and {_MAX_DIMENSION}")
        self._model = model
        self._dimension = dimension
        self._document_prefix = document_prefix
        self._query_prefix = query_prefix
        self._http = http or OllamaHttp(parse_connection(connection))

    @property
    def model(self) -> str:
        """The Ollama model name, recorded on every vector."""
        return self._model

    @property
    def dimension(self) -> int:
        """Length of every vector this embedder returns."""
        return self._dimension

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in order, embedding in batches."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _BATCH_SIZE):
            batch = [self._document_prefix + text for text in texts[start : start + _BATCH_SIZE]]
            vectors.extend(await self._embed(batch))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Return the vector for a search query."""
        (vector,) = await self._embed([self._query_prefix + text])
        return vector

    async def aclose(self) -> None:
        """Close the connection pool. Safe to call more than once."""
        await self._http.aclose()

    async def _embed(self, inputs: list[str]) -> list[list[float]]:
        payload = {"model": self._model, "input": inputs, "truncate": True}
        reply = await self._http.post(_EMBED_PATH, payload, _EmbedResponse)
        if len(reply.embeddings) != len(inputs):
            raise ProviderError(
                f"ollama returned {len(reply.embeddings)} vectors for {len(inputs)} texts"
            )
        for vector in reply.embeddings:
            if len(vector) != self._dimension:
                raise ConfigError(
                    f"ollama model {self._model!r} returns {len(vector)}-dimension vectors, "
                    f"but the embedder is configured for {self._dimension}"
                )
        return reply.embeddings
