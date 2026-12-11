"""The container builds the vLLM reranker and embedder from config and closes them on shutdown."""

import pytest

from docqa_ai_api.container import build_container
from docqa_core.config import ProviderSettings, ProvidersSettings, Settings
from docqa_core.providers.vllm import VLLMEmbedder, VLLMReranker


def vllm_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        plugins=["docqa_core.providers.vllm"],
        providers=ProvidersSettings(
            embedder=ProviderSettings(name="vllm", params={"dimension": 768}),
            reranker=ProviderSettings(
                name="vllm",
                params={
                    "model": "bge-reranker-v2-m3",
                    "connection": {"base_url": "http://vllm-rerank:8000/v1"},
                },
            ),
        ),
        _env_file=None,
    )


async def test_vllm_retrieval_models_are_built_from_config_and_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[str] = []

    async def record(self: object) -> None:
        closed.append(type(self).__name__)

    monkeypatch.setattr(VLLMEmbedder, "aclose", record)
    monkeypatch.setattr(VLLMReranker, "aclose", record)

    container = build_container(vllm_settings())
    await container.aclose()

    assert isinstance(container.reranker, VLLMReranker)
    assert isinstance(container.embedder, VLLMEmbedder)
    assert sorted(closed) == ["VLLMEmbedder", "VLLMReranker"]
