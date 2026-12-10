"""OpenAI-compatible LLM and embedder (llama.cpp, vLLM) against a mocked transport."""

import json

import httpx
import pytest
from provider_http_testing import Recorder, mock_http, record_sleeps

from docqa_core.domain import LLMDelta, LLMRequest, LLMResponse, Message, Role
from docqa_core.domain.errors import (
    ConfigError,
    ContextTooLongError,
    ProviderError,
    ProviderUnavailableError,
)
from docqa_core.domain.llm import FinishReason
from docqa_core.providers import Embedder, LLMProvider, embedders, llms
from docqa_core.providers.openai_compat import OpenAICompatEmbedder, OpenAICompatLLM
from docqa_core.value_sets import UsageKind

REQUEST = LLMRequest(
    messages=(Message(Role.SYSTEM, "Use only the sources."), Message(Role.USER, "Leave days?")),
    max_output_tokens=32,
    temperature=0.2,
    stop=("###",),
)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    return record_sleeps(monkeypatch)


def completion(text: str | None, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "qwen2.5-3b-instruct",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24},
        },
    )


def sse(*events: dict | str) -> httpx.Response:
    """Server-sent events; a string starting with ":" is sent as-is (an SSE comment)."""
    lines = [
        e
        if isinstance(e, str) and e.startswith(":")
        else f"data: {e if isinstance(e, str) else json.dumps(e)}"
        for e in events
    ]
    return httpx.Response(200, content="\n\n".join(lines) + "\n\n")


def delta(text: str | None, finish_reason: str | None = None) -> dict:
    return {
        "model": "qwen2.5-3b-instruct",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish_reason}],
    }


def test_openai_compat_providers_register_and_satisfy_the_protocols():
    assert "openai_compat" in llms
    assert "openai_compat" in embedders
    assert isinstance(llms.create("openai_compat"), LLMProvider)
    assert isinstance(embedders.create("openai_compat"), Embedder)


async def test_openai_compat_llm_generate_sends_a_chat_completion_and_maps_usage():
    recorder = Recorder(completion("Twenty days [1]"))
    llm = OpenAICompatLLM(model="qwen", http=mock_http(recorder, label="openai_compat"))

    response = await llm.generate(REQUEST)

    sent = recorder.requests[0]
    assert sent.url.path == "/chat/completions"
    body = recorder.bodies()[0]
    assert body["model"] == "qwen"
    assert body["max_tokens"] == 32
    assert body["temperature"] == 0.2
    assert body["stop"] == ["###"]
    assert body["stream"] is False
    assert "stream_options" not in body
    assert body["messages"][0] == {"role": "system", "content": "Use only the sources."}
    assert response.text == "Twenty days [1]"
    assert response.model == "qwen2.5-3b-instruct"
    assert response.finish_reason is FinishReason.STOP
    assert response.usage.kind is UsageKind.GENERATION
    assert response.usage.provider == "openai_compat"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (20, 4)


async def test_openai_compat_llm_handles_null_content_and_length_cut_off():
    llm = OpenAICompatLLM(
        model="qwen", http=mock_http(Recorder(completion(None, finish_reason="length")))
    )

    response = await llm.generate(REQUEST)

    assert response.text == ""
    assert response.finish_reason is FinishReason.LENGTH


async def test_openai_compat_llm_joins_a_base_url_that_ends_in_v1():
    recorder = Recorder(completion("ok"))
    http = mock_http(recorder, base_url="http://gpu-box:8080/v1")
    llm = OpenAICompatLLM(http=http)

    await llm.generate(REQUEST)

    assert str(recorder.requests[0].url) == "http://gpu-box:8080/v1/chat/completions"


async def test_openai_compat_sends_the_api_key_as_a_bearer_token():
    recorder = Recorder(completion("ok"))
    llm = OpenAICompatLLM(http=mock_http(recorder, api_key="s3cret"))

    await llm.generate(REQUEST)

    assert recorder.requests[0].headers["authorization"] == "Bearer s3cret"


async def test_openai_compat_llm_stream_yields_deltas_then_the_final_response():
    recorder = Recorder(
        sse(
            delta("Twenty "),
            ": keep-alive comment lines are ignored",
            delta("days"),
            delta(None, "stop"),
            {
                "model": "qwen2.5-3b-instruct",
                "choices": [],
                "usage": {"prompt_tokens": 9, "completion_tokens": 2},
            },
            "[DONE]",
        )
    )
    llm = OpenAICompatLLM(http=mock_http(recorder))

    events = [event async for event in llm.stream(REQUEST)]

    body = recorder.bodies()[0]
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert events[:2] == [LLMDelta("Twenty "), LLMDelta("days")]
    final = events[-1]
    assert isinstance(final, LLMResponse)
    assert final.text == "Twenty days"
    assert final.model == "qwen2.5-3b-instruct"
    assert (final.usage.input_tokens, final.usage.output_tokens) == (9, 2)


async def test_openai_compat_stream_without_done_marker_is_fine_after_a_finish_reason():
    llm = OpenAICompatLLM(http=mock_http(Recorder(sse(delta("ok", "length")))))

    *_, final = [event async for event in llm.stream(REQUEST)]

    assert isinstance(final, LLMResponse)
    assert final.finish_reason is FinishReason.LENGTH


async def test_openai_compat_stream_that_stops_early_is_an_error():
    llm = OpenAICompatLLM(http=mock_http(Recorder(sse(delta("Twen")))))

    with pytest.raises(ProviderUnavailableError, match="ended before"):
        _ = [event async for event in llm.stream(REQUEST)]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (
            httpx.Response(
                400,
                json={
                    "error": {
                        "code": 400,
                        "message": "the request exceeds the available context size",
                        "type": "exceed_context_size_error",
                    }
                },
            ),
            ContextTooLongError,
        ),
        (httpx.Response(401, json={"error": {"message": "invalid api key"}}), ProviderError),
        (httpx.Response(200, json={"choices": []}), ProviderError),
    ],
)
async def test_openai_compat_does_not_retry_permanent_failures(response, error):
    recorder = Recorder(response)
    llm = OpenAICompatLLM(http=mock_http(recorder))

    with pytest.raises(error) as caught:
        await llm.generate(REQUEST)

    assert not caught.value.retryable
    assert len(recorder.requests) == 1


async def test_openai_compat_error_message_comes_from_the_openai_error_object():
    llm = OpenAICompatLLM(
        http=mock_http(
            Recorder(httpx.Response(401, json={"error": {"message": "invalid api key"}}))
        )
    )

    with pytest.raises(ProviderError, match="invalid api key"):
        await llm.generate(REQUEST)


async def test_openai_compat_close_is_safe_twice():
    llm = OpenAICompatLLM(http=mock_http(Recorder(completion("ok"))))

    await llm.aclose()
    await llm.aclose()


def test_openai_compat_rejects_bad_connection_settings():
    with pytest.raises(ConfigError, match="openai_compat connection"):
        OpenAICompatLLM(connection={"max_concurrency": 0})


def embeddings(*indexes: int, dimension: int = 3) -> httpx.Response:
    data = [
        {"object": "embedding", "index": i, "embedding": [float(i)] * dimension} for i in indexes
    ]
    return httpx.Response(200, json={"object": "list", "data": data, "model": "embed"})


async def test_openai_compat_embedder_returns_vectors_in_input_order():
    recorder = Recorder(embeddings(1, 0))
    embedder = OpenAICompatEmbedder(model="nomic", dimension=3, http=mock_http(recorder))

    vectors = await embedder.embed_documents(["first", "second"])

    assert vectors == [[0.0] * 3, [1.0] * 3]
    assert recorder.requests[0].url.path == "/embeddings"
    assert recorder.bodies()[0] == {
        "model": "nomic",
        "input": ["first", "second"],
        "encoding_format": "float",
    }


async def test_openai_compat_embedder_sends_plain_text_unless_prefixes_are_set():
    recorder = Recorder(embeddings(0))
    embedder = OpenAICompatEmbedder(
        dimension=3, query_prefix="search_query: ", http=mock_http(recorder)
    )

    await embedder.embed_query("leave days")

    assert recorder.bodies()[0]["input"] == ["search_query: leave days"]


async def test_openai_compat_embedder_fails_when_the_model_dimension_differs():
    embedder = OpenAICompatEmbedder(
        dimension=768, http=mock_http(Recorder(embeddings(0, dimension=1024)))
    )

    with pytest.raises(ConfigError, match="1024-dimension"):
        await embedder.embed_query("q")


def test_openai_compat_embedder_rejects_an_impossible_dimension():
    with pytest.raises(ConfigError, match="dimension"):
        OpenAICompatEmbedder(dimension=9000)
