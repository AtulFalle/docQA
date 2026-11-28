"""Answers stored for a backend query, and the dev seed, against a Prisma-migrated database.

Needs DOCQA_TEST_DATABASE_URL (superuser DSN). The seed writes the dev tenant with the same ids
as the in-memory corpus, so a stored citation's foreign key to ``chunks`` only holds if both
sides agree.
"""

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from docqa_ai_api.dev_corpus import DEV_USERS, dev_tenant_id, dev_user_id
from docqa_ai_api.main import create_app
from docqa_ai_api.security import GROUPS_HEADER, TENANT_HEADER, USER_HEADER
from docqa_ai_api.seed import SeedSummary, run
from docqa_core.config import Settings

TEST_URL = os.environ.get("DOCQA_TEST_DATABASE_URL")
CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"
TENANT = "tenant_demo"
QUESTION = "How many days of annual leave do employees get?"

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


@pytest.fixture(scope="module")
def seeded() -> Iterator[SeedSummary]:
    summary = asyncio.run(run(app_settings(), CORPUS))
    yield summary
    engine = create_engine(_sync_url())
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM usage_events WHERE tenant_id = :t"), {"t": _tenant()})
        conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": _tenant()})
    engine.dispose()


@pytest.fixture
def db() -> Iterator[Engine]:
    engine = create_engine(_sync_url())
    yield engine
    engine.dispose()


@pytest.fixture
def client(seeded: SeedSummary) -> Iterator[TestClient]:
    with TestClient(create_app(app_settings())) as c:
        yield c


def _sync_url() -> str:
    assert TEST_URL
    return TEST_URL


def _tenant() -> UUID:
    return dev_tenant_id(TENANT)


def _headers(user: str) -> dict[str, str]:
    return {
        TENANT_HEADER: str(_tenant()),
        USER_HEADER: str(dev_user_id(TENANT, user)),
        GROUPS_HEADER: "",
    }


def _new_query(db: Engine, user: str) -> UUID:
    with db.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO queries (tenant_id, user_id, question) VALUES (:t, :u, :q)"
                " RETURNING id"
            ),
            {"t": _tenant(), "u": dev_user_id(TENANT, user), "q": QUESTION},
        ).scalar_one()


def _count(db: Engine, table: str, column: str, value: UUID) -> int:
    with db.connect() as conn:
        return conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE {column} = :v"),  # fixed names
            {"v": value},
        ).scalar_one()


def test_seed_writes_the_corpus_users_and_chunks(seeded: SeedSummary, db: Engine) -> None:
    assert seeded.tenants == 1
    assert seeded.users == len(DEV_USERS)
    assert seeded.documents == 6
    assert _count(db, "chunks", "tenant_id", _tenant()) == seeded.chunks
    assert _count(db, "document_acls", "tenant_id", _tenant()) >= seeded.documents


def test_seed_can_run_again(seeded: SeedSummary, db: Engine) -> None:
    again = asyncio.run(run(app_settings(), CORPUS))

    assert again == seeded
    assert _count(db, "documents", "tenant_id", _tenant()) == seeded.documents


def test_answer_citations_and_usage_are_stored_for_the_query(
    client: TestClient, db: Engine
) -> None:
    query_id = _new_query(db, "u_eng_1")

    r = client.post(
        "/v1/query",
        json={"question": QUESTION, "query_id": str(query_id)},
        headers=_headers("u_eng_1"),
    )

    assert r.status_code == 200
    body = r.json()
    answer_id = UUID(body["answer_id"])
    assert _count(db, "answers", "id", answer_id) == 1
    assert _count(db, "citations", "answer_id", answer_id) == len(body["citations"]) >= 1
    assert _count(db, "usage_events", "query_id", query_id) == 1


def test_streamed_answer_is_stored_when_done(client: TestClient, db: Engine) -> None:
    query_id = _new_query(db, "u_eng_1")

    r = client.post(
        "/v1/query/stream",
        json={"question": QUESTION, "query_id": str(query_id)},
        headers=_headers("u_eng_1"),
    )

    assert r.status_code == 200
    assert "event: done" in r.text
    assert _count(db, "answers", "query_id", query_id) == 1


def test_query_of_another_user_is_not_found(client: TestClient, db: Engine) -> None:
    query_id = _new_query(db, "u_hr_1")

    r = client.post(
        "/v1/query",
        json={"question": QUESTION, "query_id": str(query_id)},
        headers=_headers("u_eng_1"),
    )

    assert r.status_code == 404
    assert r.json()["error"] == "not_found"
    assert _count(db, "answers", "query_id", query_id) == 0
