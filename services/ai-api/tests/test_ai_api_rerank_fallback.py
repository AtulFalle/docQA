"""A failing reranker (a model server that is down) leaves the search order, it does not fail."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from docqa_ai_api.services.retrieval import Retriever
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import Chunk, ScoredChunk
from docqa_core.domain.errors import ConfigError, ProviderUnavailableError

TENANT = uuid.uuid4()


def scored(score: float) -> ScoredChunk:
    chunk = Chunk(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        ordinal=0,
        text=f"text {score}",
    )
    return ScoredChunk(chunk, score)


HITS = [scored(0.9), scored(0.6), scored(0.3)]


@dataclass
class Search:
    async def search(
        self, question: str, *, principal: Principal, limit: int, keywords: str = ""
    ) -> list[ScoredChunk]:
        return HITS[:limit]


@dataclass
class BrokenReranker:
    error: Exception

    async def rerank(
        self, query: str, candidates: Sequence[ScoredChunk], *, limit: int
    ) -> list[ScoredChunk]:
        raise self.error


def member() -> Principal:
    return Principal(tenant_id=TENANT, user_id=uuid.uuid4())


async def test_a_reranker_that_is_down_keeps_the_search_order() -> None:
    retriever = Retriever(
        search=Search(), reranker=BrokenReranker(ProviderUnavailableError("vllm is down"))
    )

    found = await retriever.retrieve("leave?", principal=member(), candidates=3, top_k=2)

    assert found == HITS[:2]


async def test_a_misconfigured_reranker_still_fails_loudly() -> None:
    retriever = Retriever(search=Search(), reranker=BrokenReranker(ConfigError("wrong model")))

    with pytest.raises(ConfigError):
        await retriever.retrieve("leave?", principal=member(), candidates=3, top_k=2)
