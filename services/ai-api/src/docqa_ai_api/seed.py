"""Seed Postgres with the dev corpus: ``python -m docqa_ai_api.seed [corpus_dir]`` (env=local).

Writes the same tenant, users, groups, documents, versions, ACLs and chunks that ai-api indexes
in memory from ``dev_corpus_dir``, with the same ids (``dev_corpus.py``) and the same parser and
chunker (``settings.providers``). Citations from ai-api therefore point at real rows, and the
backend can join them to document titles.

With ``retrieval.mode=hybrid`` it also embeds the chunks into the active Qdrant index, as the
worker would, creating the index if there is none, so hybrid search finds the dev corpus.

Each run replaces the dev tenants: it deletes them (their rows cascade, their Qdrant points are
deleted) and inserts them again, so it is safe to repeat. It refuses to run unless
``DOCQA_ENV=local``.
"""

import asyncio
import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path

from qdrant_client import AsyncQdrantClient
from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from docqa_ai_api.container import build_container
from docqa_ai_api.dev_corpus import (
    ALL_GROUP,
    DEV_USERS,
    MEDIA_TYPE,
    CorpusEntry,
    dev_group_id,
    dev_tenant_id,
    dev_user_id,
    read_manifest,
)
from docqa_core.config import Settings, get_settings
from docqa_core.db import make_engine, make_sessionmaker
from docqa_core.domain.documents import Chunk
from docqa_core.domain.errors import ConfigError
from docqa_core.ingestion import embedding_text
from docqa_core.providers import Chunker, Embedder, Parser
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.search_index import EmbedderSpec, resolve_index
from docqa_core.value_sets import Distance

DEFAULT_CORPUS = Path("eval/corpus/sample")
DEV_ISSUER = "docqa-dev"
EMBED_BATCH = 64
# usage_events and jobs have no foreign key to tenants, so they are deleted explicitly.
_DELETE_UNLINKED = (
    text("DELETE FROM usage_events WHERE tenant_id = :t"),
    text("DELETE FROM jobs WHERE tenant_id = :t"),
)
_INSERT_CHUNK = text(
    "INSERT INTO chunks (id, tenant_id, document_id, document_version_id, ordinal, text,"
    " text_hash, token_count, page_start, page_end, section_path, chunker_version)"
    " VALUES (:id, :t, :d, :v, :ordinal, :text, :hash, :tokens, :page_start, :page_end,"
    " :section_path, :chunker)"
)


@dataclass(frozen=True, slots=True)
class SeedSummary:
    """What the seed wrote."""

    tenants: int
    users: int
    documents: int
    chunks: int


async def seed_dev_corpus(
    engine: AsyncEngine, *, parser: Parser, chunker: Chunker, directory: Path
) -> tuple[SeedSummary, list[Chunk]]:
    """Replace each manifest tenant with its users, groups, documents, ACLs and chunks.

    Returns the summary and every chunk written, for the vector index.
    """
    by_tenant: dict[str, list[CorpusEntry]] = {}
    for entry in read_manifest(directory):
        by_tenant.setdefault(entry.tenant, []).append(entry)
    users = documents = 0
    written: list[Chunk] = []
    async with engine.begin() as conn:
        for tenant, entries in sorted(by_tenant.items()):
            await _reset_tenant(conn, tenant)
            users += await _insert_people(conn, tenant, entries)
            for entry in entries:
                written += await _insert_document(conn, entry, parser=parser, chunker=chunker)
                documents += 1
    summary = SeedSummary(
        tenants=len(by_tenant), users=users, documents=documents, chunks=len(written)
    )
    return summary, written


async def index_chunks(
    engine: AsyncEngine,
    chunks: list[Chunk],
    *,
    embedder: Embedder,
    spec: EmbedderSpec,
    qdrant_url: str,
    prefix: str,
) -> None:
    """Replace the seeded tenants' points in the active Qdrant index with ``chunks``."""
    target = await resolve_index(make_sessionmaker(engine), spec, prefix=prefix)
    client = AsyncQdrantClient(url=qdrant_url, timeout=30)
    index = QdrantIndex(client, target.collection)
    try:
        await index.ensure_collection(dimension=target.dimension, distance=Distance.COSINE)
        for tenant_id in sorted({chunk.tenant_id for chunk in chunks}, key=str):
            await index.delete_tenant(tenant_id)
        for start in range(0, len(chunks), EMBED_BATCH):
            batch = chunks[start : start + EMBED_BATCH]
            vectors = await embedder.embed_documents([embedding_text(c) for c in batch])
            await index.upsert(batch, vectors)
    finally:
        await index.aclose()


async def _reset_tenant(conn: AsyncConnection, tenant: str) -> None:
    tenant_id = dev_tenant_id(tenant)
    await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)})
    for statement in _DELETE_UNLINKED:
        await conn.execute(statement, {"t": tenant_id})
    await conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant_id})
    await conn.execute(
        text("INSERT INTO tenants (id, slug, name) VALUES (:id, :slug, :name)"),
        {"id": tenant_id, "slug": tenant.replace("_", "-"), "name": tenant},
    )


async def _insert_people(conn: AsyncConnection, tenant: str, entries: list[CorpusEntry]) -> int:
    tenant_id = dev_tenant_id(tenant)
    granted = {group for entry in entries for group in entry.groups if group != ALL_GROUP}
    member_of = {group for groups in DEV_USERS.values() for group in groups}
    await _execute_many(
        conn,
        text("INSERT INTO groups (id, tenant_id, name) VALUES (:id, :t, :name)"),
        [
            {"id": dev_group_id(tenant, group), "t": tenant_id, "name": group}
            for group in sorted(granted | member_of)
        ],
    )
    await _execute_many(
        conn,
        text(
            "INSERT INTO users (id, tenant_id, idp_issuer, external_subject, email, display_name)"
            " VALUES (:id, :t, :issuer, :subject, :email, :name)"
        ),
        [
            {
                "id": dev_user_id(tenant, user),
                "t": tenant_id,
                "issuer": DEV_ISSUER,
                "subject": user,
                "email": f"{user}@example.test",
                "name": user,
            }
            for user in sorted(DEV_USERS)
        ],
    )
    await _execute_many(
        conn,
        text("INSERT INTO group_memberships (tenant_id, group_id, user_id) VALUES (:t, :g, :u)"),
        [
            {"t": tenant_id, "g": dev_group_id(tenant, group), "u": dev_user_id(tenant, user)}
            for user, groups in sorted(DEV_USERS.items())
            for group in groups
        ],
    )
    return len(DEV_USERS)


async def _insert_document(
    conn: AsyncConnection, entry: CorpusEntry, *, parser: Parser, chunker: Chunker
) -> list[Chunk]:
    document = entry.document
    content = entry.path.read_bytes()
    parsed = parser.parse(document, content, media_type=MEDIA_TYPE)
    chunks = chunker.chunk(parsed)
    ids = {"d": document.id, "v": document.version_id, "t": document.tenant_id}
    await conn.execute(
        text("INSERT INTO documents (id, tenant_id, title) VALUES (:d, :t, :title)"),
        {**ids, "title": document.title},
    )
    await conn.execute(
        text(
            "INSERT INTO document_versions (id, tenant_id, document_id, version, content_hash,"
            " size_bytes, declared_mime, detected_mime, original_filename, status, page_count,"
            " parser, parser_version, ingested_at) VALUES (:v, :t, :d, 1, :hash, :size, :mime,"
            " :mime, :filename, 'ready', :pages, :parser, :chunker, now())"
        ),
        {
            **ids,
            "hash": hashlib.sha256(content).hexdigest(),
            "size": len(content),
            "mime": MEDIA_TYPE,
            "filename": entry.path.name,
            "pages": len(parsed.pages),
            "parser": type(parser).__name__,
            "chunker": chunker.version,
        },
    )
    await conn.execute(text("UPDATE documents SET current_version_id = :v WHERE id = :d"), ids)
    await _execute_many(conn, _INSERT_ACL, [_acl_row(entry, group) for group in entry.groups])
    await _execute_many(conn, _INSERT_CHUNK, [_chunk_row(c, chunker.version) for c in chunks])
    return chunks


_INSERT_ACL = text(
    "INSERT INTO document_acls (tenant_id, document_id, principal_type, group_id, permission)"
    " VALUES (:t, :d, :type, :g, 'read')"
)


def _acl_row(entry: CorpusEntry, group: str) -> dict[str, object]:
    tenant_wide = group == ALL_GROUP
    return {
        "t": entry.document.tenant_id,
        "d": entry.document.id,
        "type": "tenant" if tenant_wide else "group",
        "g": None if tenant_wide else dev_group_id(entry.tenant, group),
    }


def _chunk_row(chunk: Chunk, chunker_version: str) -> dict[str, object]:
    return {
        "id": chunk.id,
        "t": chunk.tenant_id,
        "d": chunk.document_id,
        "v": chunk.document_version_id,
        "ordinal": chunk.ordinal,
        "text": chunk.text,
        "hash": hashlib.sha256(chunk.text.encode()).hexdigest(),
        "tokens": len(chunk.text.split()),
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "section_path": list(chunk.section_path),
        "chunker": chunker_version,
    }


async def _execute_many(
    conn: AsyncConnection, statement: TextClause, rows: list[dict[str, object]]
) -> None:
    if rows:
        await conn.execute(statement, rows)


async def run(settings: Settings, directory: Path) -> SeedSummary:
    """Seed ``directory`` into the database of ``settings``.

    Raises:
        ConfigError: If ``env`` is not ``local``.
    """
    if settings.env != "local":
        raise ConfigError("the dev seed only runs with DOCQA_ENV=local")
    engine = make_engine(settings.database_url)
    container = build_container(settings, engine)
    try:
        summary, chunks = await seed_dev_corpus(
            engine, parser=container.parser, chunker=container.chunker, directory=directory
        )
        if settings.retrieval.mode == "hybrid":
            spec = EmbedderSpec(
                provider=settings.providers.embedder.name,
                model=container.embedder.model,
                dimension=container.embedder.dimension,
                chunker_version=container.chunker.version,
            )
            await index_chunks(
                engine,
                chunks,
                embedder=container.embedder,
                spec=spec,
                qdrant_url=settings.qdrant_url,
                prefix=settings.ingest.collection_prefix,
            )
        return summary
    finally:
        await engine.dispose()
        await container.aclose()


def main(argv: list[str]) -> int:
    """Seed the corpus in ``argv[1]`` (default ``eval/corpus/sample``) and print a summary."""
    directory = Path(argv[1]) if len(argv) > 1 else DEFAULT_CORPUS
    summary = asyncio.run(run(get_settings(), directory))
    sys.stdout.write(
        f"seeded {summary.tenants} tenant(s), {summary.users} users, "
        f"{summary.documents} documents, {summary.chunks} chunks from {directory}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
