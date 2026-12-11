"""A cross-encoder reranker served by vLLM's pooling runner (``/v1/rerank``)."""

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, JsonValue

from docqa_core.domain._checks import require
from docqa_core.domain.documents import Chunk, ScoredChunk
from docqa_core.domain.errors import ConfigError, ProviderError
from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers.retrieval import rerankers
from docqa_core.providers.vllm._served import AUTO_MODEL, LABEL, ServedModel

DEFAULT_BASE_URL = "http://localhost:8012/v1"
DEFAULT_MAX_DOCUMENT_CHARS = 4000
_RERANK_PATH = "/rerank"


class _Result(BaseModel):
    index: int
    relevance_score: float


class _RerankResponse(BaseModel):
    results: list[_Result]


@rerankers.register("vllm")
class VLLMReranker:
    """Scores (question, chunk) pairs with a cross-encoder such as ``BAAI/bge-reranker-v2-m3``.

    All candidates go to the server in one request; vLLM batches them on the GPU and returns the
    ``limit`` best with a relevance score in ``[0, 1]``. The chunk's section path is sent as a
    header line, as the fake does, so a heading such as a person's name counts. Chunks are cut
    to ``max_document_chars`` so a long one cannot push the pair past the model's context.

    Candidates arrive already filtered by tenant and ACL (ADR 0006); the reranker only reorders.
    """

    def __init__(
        self,
        *,
        model: str = AUTO_MODEL,
        max_document_chars: int = DEFAULT_MAX_DOCUMENT_CHARS,
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model and the server.

        Raises:
            ConfigError: If ``max_document_chars`` is below 1 or the connection is invalid.
        """
        if max_document_chars < 1:
            raise ConfigError(f"{LABEL} reranker: max_document_chars must be at least 1")
        self._http = http or ProviderHttp(
            parse_connection(connection, label=LABEL, default_base_url=DEFAULT_BASE_URL),
            label=LABEL,
        )
        self._served = ServedModel(self._http, model)
        self._max_chars = max_document_chars

    async def rerank(
        self, query: str, candidates: Sequence[ScoredChunk], *, limit: int
    ) -> list[ScoredChunk]:
        """Return up to ``limit`` candidates by cross-encoder relevance, best first.

        Raises:
            InvalidInputError: If ``limit`` is less than 1.
            ProviderError: If the server fails or answers with an index it was not sent.
        """
        require(limit >= 1, "limit must be at least 1")
        if not candidates:
            return []
        payload = {
            "model": await self._served.name(),
            "query": query,
            "documents": [self._document(item.chunk) for item in candidates],
            "top_n": min(limit, len(candidates)),
            "return_documents": False,
        }
        reply = await self._http.post(_RERANK_PATH, payload, _RerankResponse)
        if any(not 0 <= r.index < len(candidates) for r in reply.results):
            raise ProviderError(f"{LABEL} {_RERANK_PATH} returned an index out of range")
        ranked = sorted(reply.results, key=lambda r: -r.relevance_score)[:limit]
        return [ScoredChunk(candidates[r.index].chunk, r.relevance_score) for r in ranked]

    async def aclose(self) -> None:
        """Close the connection pool. Safe to call more than once."""
        await self._http.aclose()

    def _document(self, chunk: Chunk) -> str:
        header = " > ".join(chunk.section_path)
        text = f"{header}\n{chunk.text}" if header else chunk.text
        return text[: self._max_chars]
