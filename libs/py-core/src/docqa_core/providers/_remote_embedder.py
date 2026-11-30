"""Shared behaviour of embedders that call a model server over HTTP."""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from docqa_core.domain.errors import ConfigError, ProviderError
from docqa_core.providers._http import ProviderHttp

EMBED_BATCH_SIZE = 32
MAX_DIMENSION = 8192


class RemoteEmbedder(ABC):
    """Batching, task prefixes and output checks. Subclasses only send one batch.

    ``dimension`` is the vector size the index is created with; a model that returns another
    size fails loudly instead of corrupting the index.
    """

    def __init__(
        self,
        *,
        model: str,
        dimension: int,
        prefixes: tuple[str, str],
        http: ProviderHttp,
    ) -> None:
        """Store the settings. ``prefixes`` is ``(document_prefix, query_prefix)``.

        Raises:
            ConfigError: If ``dimension`` is outside 1..8192.
        """
        if not 1 <= dimension <= MAX_DIMENSION:
            raise ConfigError(
                f"{http.label} embedder: dimension must be between 1 and {MAX_DIMENSION}"
            )
        self._model = model
        self._dimension = dimension
        self._document_prefix, self._query_prefix = prefixes
        self._http = http

    @property
    def model(self) -> str:
        """The served model name, recorded on every vector."""
        return self._model

    @property
    def dimension(self) -> int:
        """Length of every vector this embedder returns."""
        return self._dimension

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in order, embedding in batches."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            chunk = texts[start : start + EMBED_BATCH_SIZE]
            vectors.extend(await self._embed([self._document_prefix + text for text in chunk]))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Return the vector for a search query."""
        (vector,) = await self._embed([self._query_prefix + text])
        return vector

    async def aclose(self) -> None:
        """Close the connection pool. Safe to call more than once."""
        await self._http.aclose()

    @abstractmethod
    async def _request(self, inputs: list[str]) -> list[list[float]]:
        """Send one batch to the server and return its vectors in input order."""

    async def _embed(self, inputs: list[str]) -> list[list[float]]:
        vectors = await self._request(inputs)
        if len(vectors) != len(inputs):
            raise ProviderError(
                f"{self._http.label} returned {len(vectors)} vectors for {len(inputs)} texts"
            )
        for vector in vectors:
            if len(vector) != self._dimension:
                raise ConfigError(
                    f"{self._http.label} model {self._model!r} returns {len(vector)}-dimension "
                    f"vectors, but the embedder is configured for {self._dimension}"
                )
        return vectors
