"""Local dev corpus: manifest reading, stable ids, ACL principals and indexing."""

import json
from pathlib import Path
from uuid import UUID

import pytest

from docqa_ai_api.dev_corpus import (
    dev_document_id,
    dev_group_id,
    dev_tenant_id,
    dev_user_id,
    load_dev_corpus,
    read_manifest,
)
from docqa_ai_api.services.indexing import Indexer
from docqa_core.domain import ConfigError, Document, UnsupportedMediaTypeError
from docqa_core.providers.fakes import (
    FakeEmbedder,
    InMemoryVectorStore,
    ParagraphChunker,
    PlainTextParser,
)

CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"


def make_indexer(store: InMemoryVectorStore | None = None) -> Indexer:
    return Indexer(
        parser=PlainTextParser(),
        chunker=ParagraphChunker(),
        embedder=FakeEmbedder(),
        vector_store=store or InMemoryVectorStore(),
    )


def test_dev_ids_are_stable_and_distinct():
    assert dev_tenant_id("tenant_demo") == dev_tenant_id("tenant_demo")
    assert dev_tenant_id("tenant_demo") == UUID("cea06d5b-b8c3-5beb-86b7-764edfaa6703")
    ids = {
        dev_tenant_id("tenant_demo"),
        dev_group_id("tenant_demo", "hr"),
        dev_user_id("tenant_demo", "hr"),
        dev_document_id("tenant_demo", "hr"),
    }
    assert len(ids) == 4


def test_manifest_maps_groups_to_principals():
    entries = {entry.doc_id: entry for entry in read_manifest(CORPUS)}

    policy = entries["policy_leave"].document
    resume = entries["resume_priya_sharma"].document
    assert policy.acl_principals == ("t",)
    assert resume.acl_principals == (f"g:{dev_group_id('tenant_demo', 'hr')}",)
    assert resume.tenant_id == dev_tenant_id("tenant_demo")
    assert resume.id == dev_document_id("tenant_demo", "resume_priya_sharma")
    assert resume.title == "Resume: Priya Sharma"


def test_manifest_lists_every_sample_document_in_sorted_order():
    names = [entry.doc_id for entry in read_manifest(CORPUS)]

    assert names == sorted(json.loads((CORPUS / "manifest.json").read_text()))


async def test_loading_the_corpus_indexes_every_document():
    assert await load_dev_corpus(make_indexer(), CORPUS) > len(read_manifest(CORPUS))


def test_missing_manifest_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError, match="could not be read"):
        read_manifest(tmp_path)


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ([], "must be a JSON object"),
        ({"a": "x"}, "must be an object"),
        ({"a": {"tenant_id": "t"}}, "needs tenant_id, acl_groups and title"),
        ({"missing": {"tenant_id": "t", "acl_groups": ["all"], "title": "M"}}, "is missing"),
    ],
)
def test_malformed_manifest_is_a_config_error(tmp_path, manifest, message):
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(ConfigError, match=message):
        read_manifest(tmp_path)


async def test_indexer_rejects_a_type_the_parser_cannot_read():
    document = Document(
        id=dev_document_id("t", "d"),
        tenant_id=dev_tenant_id("t"),
        version_id=dev_user_id("t", "v"),
        title="D",
    )

    with pytest.raises(UnsupportedMediaTypeError):
        await make_indexer().index(document, b"%PDF", media_type="application/pdf")


async def test_reindexing_a_document_replaces_its_chunks():
    store = InMemoryVectorStore()
    indexer = make_indexer(store)
    [entry] = [e for e in read_manifest(CORPUS) if e.doc_id == "policy_leave"]
    content = entry.path.read_bytes()

    first = await indexer.index(entry.document, content, media_type="text/markdown")
    second = await indexer.index(entry.document, content, media_type="text/markdown")
    removed = await store.delete_document(
        tenant_id=entry.document.tenant_id, document_id=entry.document.id
    )

    assert first == second == removed


def test_embedding_text_puts_the_section_path_first():
    from docqa_ai_api.services.indexing import embedding_text
    from docqa_core.domain import Chunk

    chunk = Chunk(
        id=dev_user_id("t", "c"),
        tenant_id=dev_tenant_id("t"),
        document_id=dev_document_id("t", "d"),
        document_version_id=dev_user_id("t", "v"),
        ordinal=0,
        text="7 years of Python.",
        section_path=("Priya Sharma", "Summary"),
    )
    bare = Chunk(**{**{f: getattr(chunk, f) for f in chunk.__slots__}, "section_path": ()})

    assert embedding_text(chunk) == "Priya Sharma > Summary\n7 years of Python."
    assert embedding_text(bare) == "7 years of Python."
