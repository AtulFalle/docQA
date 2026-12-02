"""The routed LLM: route choice, context budget and fallback (Discussion #179, G5)."""

import pytest

from docqa_core.domain.errors import ConfigError, ContextTooLongError, ProviderError
from docqa_core.domain.llm import LLMDelta, LLMRequest, LLMResponse, Message, Role
from docqa_core.providers.fakes import FakeLLM
from docqa_core.providers.routed import RoutedLLM


def routed(small: dict[str, object] | None = None, **params: object) -> RoutedLLM:
    return RoutedLLM(
        routes=[
            {
                "name": "small",
                "context_tokens": 1024,
                "max_question_words": 12,
                "simple_only": True,
                "provider": {"name": "fake", "params": {"model": "small", **(small or {})}},
            },
            {
                "name": "large",
                "context_tokens": 8192,
                "provider": {"name": "fake", "params": {"model": "large"}},
            },
        ],
        **params,  # type: ignore[arg-type]
    )


def ask(question: str, prompt_chars: int = 0) -> LLMRequest:
    body = "x" * prompt_chars + f"\nQuestion: {question}"
    return LLMRequest(messages=(Message(Role.USER, body),), max_output_tokens=64, question=question)


@pytest.mark.parametrize(
    ("question", "prompt_chars", "model"),
    [
        ("How many leave days do I get?", 0, "small"),
        ("Why was the travel policy changed?", 0, "large"),
        ("Compare the two leave policies", 0, "large"),
        (" ".join(["word"] * 20), 0, "large"),
        ("How many leave days do I get?", 6000, "large"),  # too big for the small window
    ],
)
async def test_routes_by_question_and_size(question, prompt_chars, model):
    reply = await routed().generate(ask(question, prompt_chars))

    assert reply.model == model


async def test_refuses_a_prompt_no_model_can_hold():
    with pytest.raises(ContextTooLongError):
        await routed().generate(ask("short?", 30_000))


async def test_falls_back_when_the_chosen_model_fails():
    llm = routed({"fail_with": "unavailable"})

    reply = await llm.generate(ask("How many leave days?"))

    assert reply.model == "large"


async def test_stream_falls_back_when_no_first_token_in_time():
    llm = routed({"latency_ms": 500}, first_token_deadline_s=0.05)

    events = [event async for event in llm.stream(ask("How many leave days?"))]

    assert all(isinstance(e, LLMDelta) for e in events[:-1])
    final = events[-1]
    assert isinstance(final, LLMResponse)
    assert final.model == "large"


async def test_raises_when_every_route_fails():
    llm = RoutedLLM(
        routes=[{"name": "only", "provider": {"name": "fake", "params": {"fail_with": "timeout"}}}]
    )

    with pytest.raises(ProviderError):
        await llm.generate(ask("anything?"))


def test_rejects_bad_config():
    with pytest.raises(ConfigError):
        RoutedLLM(routes=[])
    with pytest.raises(ConfigError):
        RoutedLLM(routes=[{"name": "x"}])


async def test_aclose_closes_every_route():
    llm = routed()
    await llm.aclose()

    assert all(isinstance(r.llm, FakeLLM) and r.llm.closed for r in llm.routes)
