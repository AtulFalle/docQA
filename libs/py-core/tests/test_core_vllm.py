"""vLLM providers against a mocked server: model discovery, per-tenant cache salt, embeddings."""

import json

import httpx
import pytest
from provider_http_testing import Recorder, mock_http, record_sleeps

from docqa_core.domain import LLMDelta, LLMRequest, LLMResponse, Message, Role
from docqa_core.domain.errors import ConfigError, ProviderUnavailableError
from docqa_core.providers import Embedder, LLMProvider, embedders, llms
from docqa_core.providers.vllm import VLLMLLM, VLLMEmbedder, served_model

TENANT = "0193b0a2-7c1e-7d3a-9f00-1a2b3c4d5e6f"


def request(cache_scope: str = TENANT) -> LLMRequest:
    return LLMRequest(
        messages=(Message(Role.SYSTEM, "Use only the sources."), Message(Role.USER, "Leave?")),
        max_output_tokens=32,
        cache_scope=cache_scope,
    )


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    return record_sleeps(monkeypatch)


class FakeVLLM:
    """Answers /models with ``served`` and chat completions with a fixed reply."""

    def __init__(self, *served: str, models_status: int = 200) -> None:
        self.served = served
        self.models_status = models_status
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.path.endswith("/models"):
            if self.models_status != 200:
                return httpx.Response(self.models_status, json={"error": {"message": "down"}})
            return httpx.Response(200, json={"data": [{"id": m} for m in self.served]})
        body = json.loads(req.content)
        if body.get("stream"):
            chunks = [
                {"model": body["model"], "choices": [{"delta": {"content": "Twenty"}}]},
                {
                    "model": body["model"],
                    "choices": [{"delta": {"content": " days"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 2},
                },
            ]
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=text)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": "Twenty days"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 2},
            },
        )

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]

    def completions(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.method == "POST"]


def llm_for(server: FakeVLLM, model: str = "auto") -> VLLMLLM:
    return VLLMLLM(model=model, http=mock_http(server, label="vllm"))


def test_vllm_providers_register_and_satisfy_the_protocols():
    assert "vllm" in llms
    assert "vllm" in embedders
    assert isinstance(VLLMLLM(), LLMProvider)
    assert isinstance(VLLMEmbedder(), Embedder)


async def test_auto_uses_the_one_served_model_and_asks_only_once():
    server = FakeVLLM("Qwen/Qwen2.5-3B-Instruct-AWQ")
    llm = llm_for(server)

    first = await llm.generate(request())
    await llm.generate(request())

    assert first.model == "Qwen/Qwen2.5-3B-Instruct-AWQ"
    assert first.text == "Twenty days"
    assert server.paths() == ["GET /models", "POST /chat/completions", "POST /chat/completions"]
    assert {c["model"] for c in server.completions()} == {"Qwen/Qwen2.5-3B-Instruct-AWQ"}


async def test_every_request_is_salted_with_its_tenant():
    server = FakeVLLM("qwen")
    llm = llm_for(server)

    await llm.generate(request())
    await llm.generate(request(cache_scope=""))

    salted, unsalted = server.completions()
    assert salted["cache_salt"] == TENANT
    assert "cache_salt" not in unsalted


async def test_streaming_resolves_the_model_and_salts_too():
    server = FakeVLLM("qwen")
    events = [event async for event in llm_for(server).stream(request())]

    assert [e.text for e in events if isinstance(e, LLMDelta)] == ["Twenty", " days"]
    final = events[-1]
    assert isinstance(final, LLMResponse)
    assert final.model == "qwen"
    assert final.usage.output_tokens == 2
    assert server.completions()[0]["cache_salt"] == TENANT


async def test_a_named_model_the_server_does_not_serve_fails_clearly():
    llm = llm_for(FakeVLLM("qwen", "llama"), model="mistral")

    with pytest.raises(ConfigError, match=r"does not serve 'mistral'; it serves qwen, llama"):
        await llm.generate(request())


async def test_auto_with_several_served_models_asks_for_a_name():
    with pytest.raises(ConfigError, match="serves qwen, llama: set model"):
        await llm_for(FakeVLLM("qwen", "llama")).generate(request())


async def test_a_down_server_raises_a_provider_error_and_is_asked_again_later():
    server = FakeVLLM("qwen", models_status=503)
    llm = llm_for(server)

    with pytest.raises(ProviderUnavailableError):
        await llm.generate(request())
    server.models_status = 200
    response = await llm.generate(request())

    assert response.model == "qwen"


async def test_served_model_accepts_an_exact_name():
    server = FakeVLLM("qwen", "llama")
    assert await served_model(mock_http(server, label="vllm"), "llama") == "llama"


async def test_get_retries_a_retryable_failure(no_backoff: list[float]):
    recorder = Recorder(
        httpx.Response(503, json={"error": {"message": "loading"}}),
        httpx.Response(200, json={"data": [{"id": "qwen"}]}),
    )
    http = mock_http(recorder, label="vllm")

    assert await served_model(http, "auto") == "qwen"
    assert len(recorder.requests) == 2
    assert len(no_backoff) == 1


async def test_the_embedder_posts_prefixed_inputs_to_the_embeddings_endpoint():
    recorder = Recorder(
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})
    )
    embedder = VLLMEmbedder(
        model="nomic-ai/nomic-embed-text-v1.5",
        dimension=3,
        query_prefix="search_query: ",
        http=mock_http(recorder, label="vllm"),
    )

    vector = await embedder.embed_query("leave days")

    assert recorder.requests[0].url.path.endswith("/embeddings")
    body = recorder.bodies()[0]
    assert body["model"] == "nomic-ai/nomic-embed-text-v1.5"
    assert body["input"] == ["search_query: leave days"]
    assert len(vector) == 3


def test_the_default_server_is_the_local_vllm_port():
    assert VLLMLLM()._http.base_url == "http://localhost:8000/v1"


def test_an_invalid_connection_is_a_config_error():
    with pytest.raises(ConfigError):
        VLLMLLM(connection={"base_url": "http://gpu:8000/v1", "max_retries": 99})


async def test_usage_names_vllm_as_the_provider():
    response = await llm_for(FakeVLLM("qwen")).generate(request())

    assert response.usage.provider == "vllm"
    assert response.usage.model == "qwen"


def embed_reply(count: int) -> httpx.Response:
    data = [{"index": i, "embedding": [0.1, 0.2, 0.3]} for i in range(count)]
    return httpx.Response(200, json={"data": data})


async def test_ingest_batches_carry_the_document_priority_and_questions_do_not():
    recorder = Recorder(embed_reply(2), embed_reply(1))
    embedder = VLLMEmbedder(dimension=3, document_priority=10, http=mock_http(recorder))

    await embedder.embed_documents(["leave policy", "notice period"])
    await embedder.embed_query("leave days")

    ingest, question = recorder.bodies()
    assert ingest["priority"] == 10
    assert "priority" not in question


async def test_no_priority_is_sent_by_default():
    recorder = Recorder(embed_reply(1))
    embedder = VLLMEmbedder(dimension=3, http=mock_http(recorder))

    await embedder.embed_documents(["leave policy"])

    assert "priority" not in recorder.bodies()[0]


def test_a_negative_document_priority_is_a_config_error():
    with pytest.raises(ConfigError, match="document_priority"):
        VLLMEmbedder(document_priority=-1)
