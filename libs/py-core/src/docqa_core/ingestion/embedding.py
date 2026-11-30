"""The text a chunk is embedded as."""

from docqa_core.domain.documents import Chunk


def embedding_text(chunk: Chunk) -> str:
    """Return the text to embed: the section path as a header line, then the chunk text.

    Facts that only appear in a heading, such as the name on a résumé, then still reach the
    vector.
    """
    if not chunk.section_path:
        return chunk.text
    return f"{' > '.join(chunk.section_path)}\n{chunk.text}"
