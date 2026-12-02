"""The worker's SQL against a migrated database: RLS context, idempotent chunks, duplicates."""

import os
import uuid
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from docqa_core.config import Settings
from docqa_core.db.session import make_engine, make_sessionmaker
from docqa_core.domain import Chunk
from docqa_core.domain.errors import ConfigError, DocumentRejectedError
from docqa_core.search_index import EmbedderSpec, resolve_index
from docqa_core.value_sets import RejectionReason, VersionStatus
from docqa_workers.container import build_ingest_activities
from docqa_workers.versions import Extracted, VersionStore

URL = os.environ.get("DOCQA_TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="DOCQA_TEST_DATABASE_URL not set"),
]
HASH = "ab" * 32


def seed() -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID], uuid.UUID, uuid.UUID]:
    """A tenant, a user, a document with two pending versions, an upload session and a job."""
    assert URL
    engine = create_engine(URL)
    with engine.begin() as db:
        tenant = db.execute(
            text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"),
            {"s": f"test-{uuid.uuid4()}"},
        ).scalar_one()
        user = db.execute(
            text(
                "INSERT INTO users (tenant_id, idp_issuer, external_subject, role)"
                " VALUES (:t, 'iss', :s, 'member') RETURNING id"
            ),
            {"t": tenant, "s": f"u-{uuid.uuid4()}"},
        ).scalar_one()
        doc = db.execute(
            text("INSERT INTO documents (tenant_id, title) VALUES (:t, 'Handbook') RETURNING id"),
            {"t": tenant},
        ).scalar_one()
        db.execute(
            text(
                "INSERT INTO document_acls (tenant_id, document_id, principal_type, user_id,"
                " permission) VALUES (:t, :d, 'user', :u, 'admin'),"
                " (:t, :d, 'tenant', NULL, 'read')"
            ),
            {"t": tenant, "d": doc, "u": user},
        )
        versions = [
            db.execute(
                text(
                    "INSERT INTO document_versions (tenant_id, document_id, version, size_bytes,"
                    " original_filename, quarantine_key) VALUES (:t, :d, :n, 10, 'h.pdf', 'q')"
                    " RETURNING id"
                ),
                {"t": tenant, "d": doc, "n": n},
            ).scalar_one()
            for n in (1, 2)
        ]
        db.execute(
            text(
                "INSERT INTO upload_sessions (tenant_id, user_id, declared_filename,"
                " declared_size_bytes, declared_mime, declared_sha256, object_key, s3_upload_id,"
                " part_size_bytes, status, expires_at, document_version_id) VALUES (:t, :u,"
                " 'h.pdf', 10, 'application/pdf', :h, 'q', 's3', 1, 'completed', now(), :v)"
            ),
            {"t": tenant, "u": user, "h": HASH, "v": versions[0]},
        )
        job = db.execute(
            text("INSERT INTO jobs (tenant_id, kind) VALUES (:t, 'ingest') RETURNING id"),
            {"t": tenant},
        ).scalar_one()
    engine.dispose()
    return tenant, user, versions, doc, job


def chunk(tenant: uuid.UUID, doc: uuid.UUID, version: uuid.UUID, n: int) -> Chunk:
    return Chunk(
        id=uuid.uuid5(version, str(n)),
        tenant_id=tenant,
        document_id=doc,
        document_version_id=version,
        ordinal=n,
        text=f"chunk {n}",
        page_start=n + 1,
        page_end=n + 1,
        section_path=("Leave",),
    )


async def test_a_version_moves_from_pending_to_ready_through_the_worker_sql() -> None:
    tenant, user, (first, second), doc, job = seed()
    engine = make_engine(URL or "")
    sessions = make_sessionmaker(engine)
    store = VersionStore(sessions)
    try:
        ctx = await store.context(tenant, first)
        assert ctx.declared_sha256 == HASH
        assert ctx.acl_principals == ("t", f"u:{user}")
        assert ctx.status is VersionStatus.PENDING

        extracted = Extracted(HASH, "application/pdf", "raw/x", 3, "pypdf")
        await store.start_processing(ctx, extracted)
        # The same content in a second version of the tenant is the duplicate rule.
        with pytest.raises(DocumentRejectedError) as caught:
            await store.start_processing(await store.context(tenant, second), extracted)
        assert caught.value.reason is RejectionReason.DUPLICATE

        chunks = [chunk(tenant, doc, first, n) for n in range(4)]
        chunks[0] = replace(chunks[0], flagged=True)  # screening rated it high risk
        await store.save_chunks(ctx, chunks, "paragraph-v1")
        await store.save_chunks(ctx, chunks, "paragraph-v1")  # a retried batch replaces rows
        await store.progress(ctx, job, step="index", current=3, total=3)

        spec = EmbedderSpec("fake", "fake-embedder-v1", 64, "paragraph-v1")
        target = await resolve_index(sessions, spec, prefix="chunks")
        assert (await resolve_index(sessions, spec, prefix="chunks")).index_id == target.index_id
        with pytest.raises(ConfigError, match="Reindexing"):
            await resolve_index(sessions, EmbedderSpec("other", "m", 8, "v"), prefix="chunks")

        await store.finish(ctx, chunk_count=3, index_id=target.index_id)
        await store.reject(await store.context(tenant, second), RejectionReason.DUPLICATE, "dup")

        check = create_engine(URL or "")
        with check.begin() as db:
            rows = db.execute(
                text("SELECT count(*) FROM chunks WHERE document_version_id = :v"), {"v": first}
            ).scalar_one()
            state = db.execute(
                text(
                    "SELECT v.status, d.current_version_id = v.id, j.progress_current,"
                    " round(v.injection_risk_score::numeric, 2)"
                    " FROM document_versions v JOIN documents d ON d.id = v.document_id,"
                    " jobs j WHERE v.id = :v AND j.id = :j"
                ),
                {"v": first, "j": job},
            ).one()
            rejected = db.execute(
                text("SELECT status, rejection_reason FROM document_versions WHERE id = :v"),
                {"v": second},
            ).one()
            terms = db.execute(
                text("SELECT term, frequency FROM tenant_terms WHERE tenant_id = :t"),
                {"t": tenant},
            ).all()
        check.dispose()
        assert dict(terms) == {"chunk": 8}  # 4 chunks, saved twice; "0".."3" are not words
        assert rows == 3  # the chunk past the final count was dropped
        assert tuple(state) == ("ready", True, 3, Decimal("0.33"))  # 1 of 3 chunks flagged
        assert tuple(rejected) == ("rejected", "duplicate")
    finally:
        await engine.dispose()


def test_the_worker_builds_its_ingest_steps_from_settings() -> None:
    activities = build_ingest_activities(Settings(), make_sessionmaker(make_engine(URL or "")))
    assert callable(activities.index_batch)
