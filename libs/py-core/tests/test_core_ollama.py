"""Ollama LLM and embedder against a mocked HTTP transport (no network)."""

import json

import httpx
import pytest

from docqa_core.domain import LLMDelta, LLMRequest, LLMResponse, Message, Role
from docqa_core.domain.errors import (
    ConfigError,
    ContextTooLongError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
)
from docqa_core.domain.llm import FinishReason
from docqa_core.providers import Embedder, LLMProvider, embedders, llms
from docqa_core.providers.ollama import (
    OllamaConnection,
    OllamaEmbedder,
    OllamaHttp,
    OllamaLLM,
    _http,
)
from docqa_core.value_sets import UsageKind

REQUEST = LLMRequest(
    messages=(Message(Role.SYSTEM, "Use only the sources."), Message(Role.USER, "Leave days?")),
    max_output_tokens=32,
    temperature=0.1,
    stop=("###",),
)


class Recorder:
    """Answers each request with the next response and remembers what was sent."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def http(recorder: Recorder, **connection: object) -> OllamaHttp:
    return OllamaHttp(
        OllamaConnection.model_validate(connection), transport=httpx.MockTransport(recorder)
    )


def chat(text: str, *, done_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "llama3.2",
            "message": {"role": "assistant", "content": text},
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": 12,
            "eval_count": 3,
        },
    )


def ndjson(*lines: dict) -> httpx.Response:
    return httpx.Response(200, content="\n".join(json.dumps(line) for line in lines) + "\n")


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(_http.asyncio, "sleep", fake_sleep)
    return slept


def test_ollama_providers_register_and_satisfy_the_protocols():
    assert "ollama" in llms
    assert "ollama" in embedders
    assert isinstance(llms.create("ollama"), LLMProvider)
    assert isinstance(embedders.create("ollama"), Embedder)


async def test_ollama_llm_generate_sends_messages_and_options_and_maps_usage():
    recorder = Recorder(chat("Twenty days [1]"))
    llm = OllamaLLM(model="llama3.2", http=http(recorder))

    response = await llm.generate(REQUEST)

    assert recorder.requests[0].url.path == "/api/chat"
    body = recorder.bodies()[0]
    assert body["model"] == "llama3.2"
    assert body["stream"] is False
    assert body["messages"][1] == {"role": "user", "content": "Leave days?"}
    assert body["options"] == {"temperature": 0.1, "num_predict": 32, "stop": ["###"]}
    assert response == LLMResponse(
        text="Twenty days [1]",
        model="llama3.2",
        usage=response.usage,
        finish_reason=FinishReason.STOP,
    )
    assert response.usage.kind is UsageKind.GENERATION
    assert response.usage.provider == "ollama"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (12, 3)


async def test_ollama_llm_reports_a_length_cut_off():
    llm = OllamaLLM(http=http(Recorder(chat("Twenty", done_reason="length"))))

    response = await llm.generate(REQUEST)

    assert response.finish_reason is FinishReason.LENGTH


async def test_ollama_llm_stream_yields_deltas_then_the_final_response():
    reply = ndjson(
        {"model": "llama3.2", "message": {"content": "Twenty "}, "done": False},
        {"model": "llama3.2", "message": {"content": "days"}, "done": False},
        {"model": "llama3.2", "message": {"content": ""}, "done": True, "eval_count": 2},
    )
    recorder = Recorder(reply)
    llm = OllamaLLM(http=http(recorder))

    events = [event async for event in llm.stream(REQUEST)]

    assert recorder.bodies()[0]["stream"] is True
    assert events[:2] == [LLMDelta("Twenty "), LLMDelta("days")]
    final = events[-1]
    assert isinstance(final, LLMResponse)
    assert final.text == "Twenty days"
    assert final.usage.output_tokens == 2


async def test_ollama_llm_stream_that_stops_early_is_an_error():
    llm = OllamaLLM(http=http(Recorder(ndjson({"message": {"content": "Twen"}, "done": False}))))

    with pytest.raises(ProviderUnavailableError, match="ended before"):
        _ = [event async for event in llm.stream(REQUEST)]


async def test_ollama_llm_stream_maps_an_error_status():
    llm = OllamaLLM(http=http(Recorder(httpx.Response(404, json={"error": "model not found"}))))

    with pytest.raises(ProviderUnavailableError, match="ollama pull"):
        _ = [event async for event in llm.stream(REQUEST)]


async def test_ollama_retries_server_errors_with_backoff_then_succeeds(no_backoff):
    recorder = Recorder(httpx.Response(503), httpx.Response(502), chat("ok"))
    llm = OllamaLLM(http=http(recorder, max_retries=2))

    response = await llm.generate(REQUEST)

    assert response.text == "ok"
    assert len(recorder.requests) == 3
    assert len(no_backoff) == 2
    assert no_backoff[1] > 0


async def test_ollama_gives_up_after_max_retries():
    recorder = Recorder(httpx.Response(500, json={"error": "boom"}))
    llm = OllamaLLM(http=http(recorder, max_retries=1))

    with pytest.raises(ProviderUnavailableError, match="boom") as caught:
        await llm.generate(REQUEST)

    assert caught.value.retryable
    assert len(recorder.requests) == 2


async def test_ollama_waits_as_long_as_a_rate_limit_asks(no_backoff):
    recorder = Recorder(httpx.Response(429, headers={"retry-after": "3"}), chat("ok"))
    llm = OllamaLLM(http=http(recorder))

    await llm.generate(REQUEST)

    assert no_backoff == [3.0]


async def test_ollama_rate_limit_without_retries_is_raised():
    recorder = Recorder(httpx.Response(429, headers={"retry-after": "soon"}))
    llm = OllamaLLM(http=http(recorder, max_retries=0))

    with pytest.raises(RateLimitedError) as caught:
        await llm.generate(REQUEST)

    assert caught.value.retry_after_s is None


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(404, json={"error": "model 'x' not found"}), ProviderUnavailableError),
        (httpx.Response(400, json={"error": "input exceeds context length"}), ContextTooLongError),
        (httpx.Response(400, text="bad request"), ProviderError),
        (httpx.Response(200, json={"message": "not a chunk"}), ProviderError),
    ],
)
async def test_ollama_does_not_retry_permanent_failures(response, error):
    recorder = Recorder(response)
    llm = OllamaLLM(http=http(recorder))

    with pytest.raises(error) as caught:
        await llm.generate(REQUEST)

    assert not caught.value.retryable
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.ReadTimeout("slow"), ProviderTimeoutError),
        (httpx.ConnectError("refused"), ProviderUnavailableError),
    ],
)
async def test_ollama_maps_transport_failures(failure, error):
    llm = OllamaLLM(http=http(Recorder(failure), max_retries=0))

    with pytest.raises(error):
        await llm.generate(REQUEST)
    with pytest.raises(error):
        _ = [event async for event in llm.stream(REQUEST)]


async def test_ollama_close_is_safe_twice():
    llm = OllamaLLM(http=http(Recorder(chat("ok"))))

    await llm.aclose()
    await llm.aclose()


def test_ollama_rejects_bad_connection_settings():
    with pytest.raises(ConfigError, match="connection"):
        OllamaLLM(connection={"timeout_s": 0})
    with pytest.raises(ConfigError, match="connection"):
        OllamaEmbedder(connection={"base_uri": "http://x"})


def vectors(count: int, dimension: int = 4) -> httpx.Response:
    return httpx.Response(200, json={"embeddings": [[0.5] * dimension] * count})


async def test_ollama_embedder_batches_documents_with_the_document_prefix():
    recorder = Recorder(vectors(32), vectors(8))
    embedder = OllamaEmbedder(dimension=4, http=http(recorder))

    result = await embedder.embed_documents([f"text {i}" for i in range(40)])

    assert len(result) == 40
    first, second = recorder.bodies()
    assert recorder.requests[0].url.path == "/api/embed"
    assert first["model"] == "nomic-embed-text"
    assert len(first["input"]) == 32
    assert len(second["input"]) == 8
    assert first["input"][0] == "search_document: text 0"


async def test_ollama_embedder_embeds_a_query_with_the_query_prefix():
    recorder = Recorder(vectors(1))
    embedder = OllamaEmbedder(dimension=4, query_prefix="", http=http(recorder))

    vector = await embedder.embed_query("leave days")

    assert vector == [0.5] * 4
    assert recorder.bodies()[0]["input"] == ["leave days"]
    assert (embedder.model, embedder.dimension) == ("nomic-embed-text", 4)


async def test_ollama_embedder_skips_the_call_for_no_texts():
    recorder = Recorder(vectors(1))
    embedder = OllamaEmbedder(dimension=4, http=http(recorder))

    assert await embedder.embed_documents([]) == []
    assert recorder.requests == []
    await embedder.aclose()


async def test_ollama_embedder_fails_when_the_model_dimension_differs():
    embedder = OllamaEmbedder(dimension=768, http=http(Recorder(vectors(1, dimension=1024))))

    with pytest.raises(ConfigError, match="1024-dimension"):
        await embedder.embed_query("q")


async def test_ollama_embedder_fails_when_vectors_are_missing():
    embedder = OllamaEmbedder(dimension=4, http=http(Recorder(vectors(1))))

    with pytest.raises(ProviderError, match="1 vectors for 2 texts"):
        await embedder.embed_documents(["a", "b"])


def test_ollama_embedder_rejects_an_impossible_dimension():
    with pytest.raises(ConfigError, match="dimension"):
        OllamaEmbedder(dimension=0)
