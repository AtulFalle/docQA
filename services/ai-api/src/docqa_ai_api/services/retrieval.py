"""Find the chunks a principal may see that best match a question."""

from dataclasses import dataclass

from docqa_core.domain.access import Principal
from docqa_core.domain.documents import ScoredChunk
from docqa_core.providers import Embedder, Reranker, VectorStore


@dataclass(frozen=True, slots=True)
class Retriever:
    """Embed the question, search with the ACL pre-filter, then rerank.

    The vector store applies the tenant and principal-set filter before ranking (ADR 0006),
    so nothing the principal may not see can reach the reranker or the model.
    """

    embedder: Embedder
    vector_store: VectorStore
    reranker: Reranker

    async def retrieve(
        self, question: str, *, principal: Principal, candidates: int, top_k: int
    ) -> list[ScoredChunk]:
        """Return up to ``top_k`` chunks, most relevant first."""
        query = await self.embedder.embed_query(question)
        hits = await self.vector_store.search(query, principal=principal, limit=candidates)
        if not hits:
            return []
        return await self.reranker.rerank(question, hits, limit=top_k)
