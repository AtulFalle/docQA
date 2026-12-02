"""Spelling correction before retrieval (Discussion #179, G8)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from docqa_ai_api.services import spelling
from docqa_ai_api.services.retrieval import Retriever
from docqa_ai_api.services.spelling import QuestionSpeller, SpellingMetrics
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import Chunk, ScoredChunk

TENANT = uuid.uuid4()


def member(tenant: uuid.UUID = TENANT) -> Principal:
    return Principal(tenant_id=tenant, user_id=uuid.uuid4())


@dataclass
class Vocabulary:
    revision: str = "r1"
    terms: dict[str, int] = field(default_factory=lambda: {"kulkarni": 3})
    loads: int = 0

    async def current(self, principal: Principal) -> str:
        return self.revision

    async def load(self, principal: Principal) -> dict[str, int]:
        self.loads += 1
        return self.terms


def speller(vocabulary: Vocabulary) -> QuestionSpeller:
    return QuestionSpeller(
        revision=vocabulary.current, terms=vocabulary.load, metrics=SpellingMetrics.create()
    )


@dataclass
class Recorder:
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def search(
        self, question: str, *, principal: Principal, limit: int, keywords: str = ""
    ) -> list[ScoredChunk]:
        self.calls.append((question, keywords))
        chunk = Chunk(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            ordinal=0,
            text="text",
        )
        return [ScoredChunk(chunk, 1.0)]

    async def rerank(
        self, question: str, candidates: Sequence[ScoredChunk], *, limit: int
    ) -> list[ScoredChunk]:
        self.calls.append((question, "rerank"))
        return list(candidates)[:limit]


async def test_retrieval_uses_the_corrected_reading_and_keeps_the_original_keywords() -> None:
    recorder = Recorder()
    retriever = Retriever(search=recorder, reranker=recorder, speller=speller(Vocabulary()))

    await retriever.retrieve("leave of kulkarnii", principal=member(), candidates=5, top_k=1)
    await retriever.retrieve("leave of kulkarni", principal=member(), candidates=5, top_k=1)

    assert recorder.calls == [
        ("leave of kulkarni", "leave of kulkarnii"),
        ("leave of kulkarni", "rerank"),
        ("leave of kulkarni", ""),  # nothing corrected: no extra keywords
        ("leave of kulkarni", "rerank"),
    ]


async def test_a_tenant_speller_is_rebuilt_only_when_its_content_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vocabulary = Vocabulary()
    corrector = speller(vocabulary)

    await corrector.correct("q", principal=member())
    await corrector.correct("q", principal=member())  # within REFRESH_S: not even checked
    monkeypatch.setattr(spelling, "REFRESH_S", 0.0)
    await corrector.correct("q", principal=member())  # checked, same revision
    vocabulary.revision, vocabulary.terms = "r2", {"okonkwo": 1}
    assert await corrector.correct("okonkwoo", principal=member()) == "okonkwo"

    assert vocabulary.loads == 2


async def test_the_least_recently_built_tenant_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spelling, "MAX_TENANTS", 1)
    vocabulary = Vocabulary()
    corrector = speller(vocabulary)
    first = member()

    for principal in (first, member(uuid.uuid4()), first):
        await corrector.correct("q", principal=principal)

    assert vocabulary.loads == 3
