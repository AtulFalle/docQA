"""Turn a document file into searchable chunks: parse, chunk, embed, store.

Each chunk is embedded with a contextual header, its section path (for example
``Priya Sharma > Summary``), in front of its text. Facts that only appear in a heading, such as
the name on a résumé, then still reach the vector (plan v1, section 5).
"""

from dataclasses import dataclass

from docqa_core.domain.documents import Chunk, Document
from docqa_core.domain.errors import UnsupportedMediaTypeError
from docqa_core.providers import Chunker, Embedder, Parser, VectorStore

EMBED_BATCH = 64


@dataclass(frozen=True, slots=True)
class Indexer:
    """Indexes one document version, replacing whatever was stored for that document."""

    parser: Parser
    chunker: Chunker
    embedder: Embedder
    vector_store: VectorStore

    async def index(self, document: Document, content: bytes, *, media_type: str) -> int:
        """Index ``content`` as ``document`` and return the number of chunks stored.

        Raises:
            UnsupportedMediaTypeError: If the parser does not handle ``media_type``.
            InvalidInputError: If the content cannot be parsed.
        """
        if not self.parser.supports(media_type):
            raise UnsupportedMediaTypeError(f"no parser for {media_type!r}")
        chunks = self.chunker.chunk(self.parser.parse(document, content, media_type=media_type))
        await self.vector_store.delete_document(
            tenant_id=document.tenant_id, document_id=document.id
        )
        for start in range(0, len(chunks), EMBED_BATCH):
            batch = chunks[start : start + EMBED_BATCH]
            vectors = await self.embedder.embed_documents([embedding_text(c) for c in batch])
            await self.vector_store.upsert(batch, vectors)
        return len(chunks)


def embedding_text(chunk: Chunk) -> str:
    """Return the text to embed: the section path as a header line, then the chunk text."""
    if not chunk.section_path:
        return chunk.text
    return f"{' > '.join(chunk.section_path)}\n{chunk.text}"
