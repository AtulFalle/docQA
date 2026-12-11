"""The vLLM reranker against a mocked ``/v1/rerank``: order, scores, headers and failures."""

import json
from uuid import uuid4

import httpx
import pytest
from provider_http_testing import mock_http, record_sleeps

from docqa_core.domain import Chunk, ConfigError, InvalidInputError, ScoredChunk
from docqa_core.domain.errors import ProviderError
from docqa_core.providers import Reranker, rerankers
from docqa_core.providers.vllm import VLLMReranker

TENANT = uuid4()


def chunk(text: str, *section: str) -> Chunk:
    return Chunk(
        id=uuid4(),
        tenant_id=TENANT,
        document_id=uuid4(),
        document_version_id=uuid4(),
        ordinal=0,
        text=text,
        section_path=section,
        acl_principals=("t",),
    )


CANDIDATES = [
    ScoredChunk(chunk("30 days notice"), 0.9),
    ScoredChunk(chunk("18 days of annual leave per year", "HR policy", "Leave"), 0.4),
    ScoredChunk(chunk("Parking is free"), 0.2),
]


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    return record_sleeps(monkeypatch)


class FakeRerankServer:
    """Serves one model and scores documents with fixed ``scores``, best ``top_n`` first."""

    def __init__(self, scores: list[float], *, model: str = "bge-reranker-v2-m3") -> None:
        self.scores = scores
        self.model = model
        self.bodies: list[dict] = []
        self.paths: list[str] = []
        self.results: list[dict] | None = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.paths.append(f"{req.method} {req.url.path}")
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": self.model}]})
        body = json.loads(req.content)
        self.bodies.append(body)
        results = (
            self.results
            or sorted(
                ({"index": i, "relevance_score": s} for i, s in enumerate(self.scores)),
                key=lambda r: -r["relevance_score"],
            )[: body["top_n"]]
        )
        return httpx.Response(200, json={"model": body["model"], "results": results})


def reranker_for(server: FakeRerankServer, max_document_chars: int = 4000) -> VLLMReranker:
    http = mock_http(server, label="vllm")
    return VLLMReranker(http=http, max_document_chars=max_document_chars)


def test_the_vllm_reranker_registers_and_satisfies_the_protocol():
    assert "vllm" in rerankers
    assert isinstance(VLLMReranker(), Reranker)


async def test_candidates_come_back_in_the_server_order_with_its_scores():
    server = FakeRerankServer([0.1, 0.95, 0.02])

    ranked = await reranker_for(server).rerank("How much leave?", CANDIDATES, limit=2)

    assert [r.chunk for r in ranked] == [CANDIDATES[1].chunk, CANDIDATES[0].chunk]
    assert [r.score for r in ranked] == [0.95, 0.1]


async def test_one_request_carries_every_candidate_with_its_section_header():
    server = FakeRerankServer([0.1, 0.95, 0.02])

    await reranker_for(server).rerank("How much leave?", CANDIDATES, limit=2)

    assert server.paths == ["GET /models", "POST /rerank"]
    (body,) = server.bodies
    assert body["model"] == "bge-reranker-v2-m3"
    assert body["query"] == "How much leave?"
    assert body["top_n"] == 2
    assert body["return_documents"] is False
    assert body["documents"] == [
        "30 days notice",
        "HR policy > Leave\n18 days of annual leave per year",
        "Parking is free",
    ]


async def test_long_chunks_are_cut_and_top_n_never_exceeds_the_candidates():
    server = FakeRerankServer([0.5])
    long = [ScoredChunk(chunk("x" * 50), 0.3)]

    ranked = await reranker_for(server, max_document_chars=10).rerank("q", long, limit=5)

    assert server.bodies[0]["documents"] == ["x" * 10]
    assert server.bodies[0]["top_n"] == 1
    assert len(ranked) == 1


async def test_no_candidates_means_no_request():
    server = FakeRerankServer([])

    assert await reranker_for(server).rerank("q", [], limit=3) == []
    assert server.paths == []


async def test_a_limit_below_one_is_invalid():
    with pytest.raises(InvalidInputError):
        await reranker_for(FakeRerankServer([0.1])).rerank("q", CANDIDATES, limit=0)


async def test_an_index_the_server_was_not_sent_is_a_provider_error():
    server = FakeRerankServer([0.1, 0.2, 0.3])
    server.results = [{"index": 7, "relevance_score": 0.9}]

    with pytest.raises(ProviderError, match="index out of range"):
        await reranker_for(server).rerank("q", CANDIDATES, limit=1)


def test_the_default_server_is_the_local_rerank_port():
    assert VLLMReranker()._http.base_url == "http://localhost:8012/v1"


def test_max_document_chars_must_be_positive():
    with pytest.raises(ConfigError, match="max_document_chars"):
        VLLMReranker(max_document_chars=0)
