"""Redis caches for embeddings and answers, with an in-memory stand-in for Redis."""

from dataclasses import replace
from uuid import uuid4

import pytest
from opentelemetry.metrics import NoOpMeter
from redis.exceptions import ConnectionError as RedisConnectionError
from test_ai_api_answering import make_answerer, principal

from docqa_ai_api.services.cache import AnswerCache, CachedEmbedder
from docqa_core.config import CacheSettings, RetrievalSettings, Settings
from docqa_core.domain import Principal
from docqa_core.domain.answers import Answer, Citation
from docqa_core.providers.fakes import FakeEmbedder, FakeLLM
from docqa_core.value_sets import UserRole

LOOKUPS = NoOpMeter("test").create_counter("lookups")
QUESTION = "How many days of annual leave do employees get?"


class FakeRedis:
    def __init__(self, *, down: bool = False) -> None:
        self.data: dict[str, bytes] = {}
        self.down = down

    async def get(self, name: str) -> bytes | None:
        if self.down:
            raise RedisConnectionError("down")
        return self.data.get(name)

    async def set(self, name: str, value: bytes, *, ex: int) -> bool:
        if self.down:
            raise RedisConnectionError("down")
        self.data[name] = value
        return True


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__(dimension=8)
        self.queries = 0

    async def embed_query(self, text: str) -> list[float]:
        self.queries += 1
        return await super().embed_query(text)


async def test_a_repeated_question_skips_the_embedding_model() -> None:
    inner, redis = CountingEmbedder(), FakeRedis()
    cached = CachedEmbedder(inner, redis, ttl_s=60, lookups=LOOKUPS)

    first = await cached.embed_query("leave policy")
    second = await cached.embed_query("leave policy")

    assert second == pytest.approx(first)
    assert inner.queries == 1
    assert (cached.model, cached.dimension) == (inner.model, inner.dimension)


async def test_redis_being_down_never_fails_a_question() -> None:
    inner = CountingEmbedder()
    cached = CachedEmbedder(inner, FakeRedis(down=True), ttl_s=60, lookups=LOOKUPS)

    assert len(await cached.embed_query("leave policy")) == 8
    assert len(await cached.embed_documents(["a"])) == 1


def answer_cache(redis: FakeRedis, revision: str = "r1") -> AnswerCache:
    async def current(_principal: Principal) -> str:
        return revision

    return AnswerCache(redis, revision=current, model="fake/answer_v1", ttl_s=60, lookups=LOOKUPS)


async def test_only_identical_access_to_identical_content_shares_an_entry() -> None:
    redis = FakeRedis()
    hr, hr_again = principal("hr"), principal("hr")
    key = await answer_cache(redis).key_for(hr, QUESTION)

    assert await answer_cache(redis).key_for(hr_again, QUESTION.upper()) == key
    assert await answer_cache(redis).key_for(principal("legal"), QUESTION) != key
    assert await answer_cache(redis).key_for(replace(hr, role=UserRole.ADMIN), QUESTION) != key
    assert await answer_cache(redis, revision="r2").key_for(hr, QUESTION) != key


async def test_answers_round_trip_without_their_usage() -> None:
    cache = answer_cache(FakeRedis())
    citation = Citation(
        ordinal=1,
        chunk_id=uuid4(),
        document_id=uuid4(),
        document_version_id=uuid4(),
        page_start=2,
        page_end=2,
    )
    answer = Answer(text="18 days [1].", citations=(citation,), model="m", prompt_version="v")

    await cache.put("k", answer)

    assert await cache.get("k") == answer
    assert await cache.get("missing") is None


async def test_the_answerer_calls_the_model_once_for_a_repeated_question() -> None:
    llm = FakeLLM()
    answerer = replace(await make_answerer(llm), cache=answer_cache(FakeRedis()))

    first = await answerer.answer(QUESTION, principal=principal())
    second = await answerer.answer(QUESTION, principal=principal())
    streamed = [event async for event in answerer.stream(QUESTION, principal=principal())]

    assert (second.text, second.citations) == (first.text, first.citations)
    assert second.usage == ()
    assert llm.calls == 1
    assert streamed[-1].answer == second  # type: ignore[union-attr]


async def test_a_streamed_answer_is_cached_too() -> None:
    llm = FakeLLM()
    answerer = replace(await make_answerer(llm), cache=answer_cache(FakeRedis()))

    [event async for event in answerer.stream(QUESTION, principal=principal())]
    await answerer.answer(QUESTION, principal=principal())

    assert llm.calls == 1


def test_the_cache_needs_hybrid_retrieval() -> None:
    with pytest.raises(ValueError, match=r"cache.enabled needs retrieval.mode=hybrid"):
        Settings(cache=CacheSettings(enabled=True), _env_file=None)  # type: ignore[call-arg]
    Settings(  # type: ignore[call-arg]
        cache=CacheSettings(enabled=True),
        retrieval=RetrievalSettings(mode="hybrid"),
        _env_file=None,
    )
