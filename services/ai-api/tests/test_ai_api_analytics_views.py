"""The analytics views Grafana reads, against a Prisma-migrated database.

They must show every tenant's answers, usage and documents to the docqa_analytics role, with no
RLS context, while that role can read nothing else and no view carries question, answer or
document text. Needs DOCQA_TEST_DATABASE_URL (superuser DSN).
"""

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError

from docqa_ai_api.dev_corpus import dev_tenant_id, dev_user_id
from docqa_ai_api.main import create_app
from docqa_ai_api.security import GROUPS_HEADER, TENANT_HEADER, USER_HEADER
from docqa_ai_api.seed import run
from docqa_core.config import Settings

TEST_URL = os.environ.get("DOCQA_TEST_DATABASE_URL")
CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"
TENANT = "tenant_demo"
QUESTION = "How many days of annual leave do employees get?"
VIEWS = ("queries", "answers", "cited_documents", "usage", "feedback", "document_versions")
TEXT_COLUMNS = {"question", "text", "quote", "comment", "content", "error_message"}

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not TEST_URL, reason="DOCQA_TEST_DATABASE_URL not set"),
]


def app_settings() -> Settings:
    assert TEST_URL
    return Settings(  # type: ignore[call-arg]
        database_url=TEST_URL,
        log_json=False,
        internal_auth="dev_headers",
        dev_corpus_dir=CORPUS,
        _env_file=None,
    )


def tenant() -> UUID:
    return dev_tenant_id(TENANT)


@pytest.fixture(scope="module")
def db() -> Iterator[Engine]:
    assert TEST_URL
    engine = create_engine(TEST_URL)
    asyncio.run(run(app_settings(), CORPUS))
    yield engine
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM usage_events WHERE tenant_id = :t"), {"t": tenant()})
        conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant()})
    engine.dispose()


@pytest.fixture(scope="module")
def answered(db: Engine) -> dict[str, Any]:
    """Ask one question through ai-api for a query row, as the backend will."""
    with db.begin() as conn:
        query_id = conn.execute(
            text(
                "INSERT INTO queries (tenant_id, user_id, question, latency_ms)"
                " VALUES (:t, :u, :q, 120) RETURNING id"
            ),
            {"t": tenant(), "u": dev_user_id(TENANT, "u_eng_1"), "q": QUESTION},
        ).scalar_one()
    headers = {
        TENANT_HEADER: str(tenant()),
        USER_HEADER: str(dev_user_id(TENANT, "u_eng_1")),
        GROUPS_HEADER: "",
    }
    with TestClient(create_app(app_settings())) as client:
        body = client.post(
            "/v1/query", json={"question": QUESTION, "query_id": str(query_id)}, headers=headers
        ).json()
    return {"query_id": query_id, **body}


def as_analytics(db: Engine, sql: str, **params: object) -> list[dict[str, Any]]:
    """Run ``sql`` as docqa_analytics, with no tenant context."""
    with db.connect() as conn, conn.begin():
        conn.execute(text("SET LOCAL ROLE docqa_analytics"))
        return [dict(row) for row in conn.execute(text(sql), params).mappings()]


def test_an_answer_shows_up_with_its_citations_and_no_text(
    db: Engine, answered: dict[str, Any]
) -> None:
    [row] = as_analytics(
        db, "SELECT * FROM analytics.answers WHERE query_id = :q", q=answered["query_id"]
    )

    assert row["tenant"]
    assert row["answer_id"] == UUID(answered["answer_id"])
    assert row["model"] == "fake-llm"
    assert row["prompt_version"] == "answer_v1"
    assert row["citation_count"] == len(answered["citations"]) >= 1
    assert row["abstained"] is False
    assert row["latency_ms"] == 120


def test_usage_and_cited_documents_are_visible_across_tenants(
    db: Engine, answered: dict[str, Any]
) -> None:
    usage = as_analytics(
        db, "SELECT * FROM analytics.usage WHERE query_id = :q", q=answered["query_id"]
    )
    cited = as_analytics(
        db,
        "SELECT * FROM analytics.cited_documents WHERE answer_id = :a",
        a=answered["answer_id"],
    )

    assert [row["model"] for row in usage] == ["fake-llm"]
    assert usage[0]["input_tokens"] > 0
    assert cited
    assert all(row["document_title"] for row in cited)


def test_seeded_document_versions_are_listed_as_ready(db: Engine) -> None:
    rows = as_analytics(
        db,
        "SELECT status, count(*) AS n FROM analytics.document_versions"
        " WHERE tenant_id = :t GROUP BY status",
        t=tenant(),
    )

    assert rows == [{"status": "ready", "n": 6}]


def test_the_analytics_role_cannot_read_base_tables(db: Engine) -> None:
    for table in ("answers", "queries", "citations", "chunks"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            as_analytics(db, f"SELECT 1 FROM {table} LIMIT 1")  # fixed table names


def test_no_view_exposes_text_columns(db: Engine) -> None:
    rows = as_analytics(
        db,
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = 'analytics'",
    )

    assert {row["table_name"] for row in rows} == set(VIEWS)
    assert not {row["column_name"] for row in rows} & TEXT_COLUMNS
