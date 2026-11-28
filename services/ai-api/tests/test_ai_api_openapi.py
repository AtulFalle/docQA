import json
from pathlib import Path

from docqa_ai_api.openapi import build_openapi, main

COMMITTED = Path(__file__).parents[3] / "libs/shared/contracts/openapi/ai-api.openapi.json"


def test_openapi_documents_every_route_with_a_schema() -> None:
    doc = build_openapi()
    assert set(doc["paths"]) == {
        "/healthz",
        "/readyz",
        "/v1/info",
        "/v1/query",
        "/v1/query/stream",
    }
    schemas = doc["components"]["schemas"]
    assert {
        "LivenessResponse",
        "ReadinessResponse",
        "ServiceInfo",
        "QueryRequest",
        "QueryResponse",
        "CitationResponse",
        "ErrorResponse",
    } <= set(schemas)
    readyz = doc["paths"]["/readyz"]["get"]["responses"]
    assert readyz["503"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ReadinessResponse"
    }


def test_committed_document_is_current() -> None:
    assert json.loads(COMMITTED.read_text(encoding="utf-8")) == build_openapi(), (
        "ai-api OpenAPI changed: run `make contracts` and commit the result"
    )


def test_main_writes_sorted_json(tmp_path: Path) -> None:
    out = tmp_path / "ai-api.json"
    assert main(["openapi", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert json.loads(text) == build_openapi()


def test_query_documents_its_error_envelope() -> None:
    responses = build_openapi()["paths"]["/v1/query"]["post"]["responses"]
    assert {"200", "401", "422", "429", "502", "503", "504"} <= set(responses)
    assert responses["401"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }


def test_query_stream_documents_its_event_stream() -> None:
    post = build_openapi()["paths"]["/v1/query/stream"]["post"]
    ok = post["responses"]["200"]
    assert "text/event-stream" in ok["content"]
    assert "delta" in ok["description"]
    assert "done" in ok["description"]
