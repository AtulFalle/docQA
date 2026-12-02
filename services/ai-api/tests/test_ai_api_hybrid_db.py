"""Hybrid retrieval on a real Postgres and Qdrant: the ACL pre-filter in both searches.

Needs DOCQA_TEST_DATABASE_URL (superuser DSN, Prisma-migrated) and DOCQA_TEST_QDRANT_URL. Seeds
the sample corpus in hybrid mode, as `make seed` does, and checks the eval ACL case: ``u_eng_1``
never retrieves HR documents, through either the vector or the keyword search.
"""

import asyncio
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text

from docqa_ai_api.container import build_container
from docqa_ai_api.dev_corpus import (
    DEV_USERS,
    dev_document_id,
    dev_group_id,
    dev_tenant_id,
    dev_user_id,
)
from docqa_ai_api.seed import run
from docqa_core.config import RetrievalSettings, Settings
from docqa_core.db import make_engine
from docqa_core.domain.access import Principal
from docqa_core.value_sets import UserRole

DB_URL = os.environ.get("DOCQA_TEST_DATABASE_URL")
QDRANT_URL = os.environ.get("DOCQA_TEST_QDRANT_URL")
CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"
TENANT = "tenant_demo"
HR_DOCS = ("resume_priya_sharma", "resume_arjun_mehta", "resume_neha_kulkarni")
QUESTION = "Priya Sharma resume experience skills and annual leave"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (DB_URL and QDRANT_URL), reason="needs a test database and Qdrant"),
]


def hybrid_settings() -> Settings:
    assert DB_URL
    assert QDRANT_URL
    return Settings(  # type: ignore[call-arg]
        database_url=DB_URL,
        qdrant_url=QDRANT_URL,
        log_json=False,
        retrieval=RetrievalSettings(mode="hybrid"),
        _env_file=None,
    )


@pytest.fixture(scope="module", autouse=True)
def seeded() -> Iterator[None]:
    asyncio.run(run(hybrid_settings(), CORPUS))
    yield
    asyncio.run(_drop_tenant())


async def _drop_tenant() -> None:
    engine = make_engine(hybrid_settings().database_url)
    tenant = dev_tenant_id(TENANT)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM usage_events WHERE tenant_id = :t"), {"t": tenant})
        await conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant})
    await engine.dispose()


def dev_principal(user: str, *, role: UserRole = UserRole.MEMBER) -> Principal:
    return Principal(
        tenant_id=dev_tenant_id(TENANT),
        user_id=dev_user_id(TENANT, user),
        group_ids=frozenset(dev_group_id(TENANT, group) for group in DEV_USERS[user]),
        role=role,
    )


def documents_found(question: str, principal: Principal) -> set[uuid.UUID]:
    async def search() -> set[uuid.UUID]:
        settings = hybrid_settings()
        engine = make_engine(settings.database_url)
        container = build_container(settings, engine)
        try:
            found = await container.retriever.search.search(question, principal=principal, limit=50)
            return {hit.chunk.document_id for hit in found}
        finally:
            await container.aclose()
            await engine.dispose()

    return asyncio.run(search())


def docs(*names: str) -> set[uuid.UUID]:
    return {dev_document_id(TENANT, name) for name in names}


def test_engineers_never_retrieve_hr_documents() -> None:
    found = documents_found(QUESTION, dev_principal("u_eng_1"))

    assert docs("policy_leave") <= found
    assert found.isdisjoint(docs(*HR_DOCS))


def test_hr_and_tenant_admins_retrieve_the_resumes() -> None:
    assert docs("resume_priya_sharma") <= documents_found(QUESTION, dev_principal("u_hr_1"))
    admin = dev_principal("u_eng_1", role=UserRole.ADMIN)
    assert docs("resume_priya_sharma", "policy_leave") <= documents_found(QUESTION, admin)


def test_another_tenant_retrieves_nothing() -> None:
    stranger = Principal(tenant_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.ADMIN)

    assert documents_found("annual leave", stranger) == set()


def test_questions_are_corrected_towards_the_tenant_terms() -> None:
    async def correct(question: str) -> str:
        settings = hybrid_settings()
        engine = make_engine(settings.database_url)
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO tenant_terms (tenant_id, term, frequency) VALUES (:t, :w, 2)"),
                {"t": dev_tenant_id(TENANT), "w": "kulkarni"},
            )
        container = build_container(settings, engine)
        try:
            speller = container.retriever.speller
            assert speller is not None
            return await speller.correct(question, principal=dev_principal("u_hr_1"))
        finally:
            await container.aclose()
            await engine.dispose()

    assert asyncio.run(correct("anual leave for kulkarnii")) == "annual leave for kulkarni"
