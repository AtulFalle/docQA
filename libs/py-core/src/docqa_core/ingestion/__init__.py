"""Ingestion building blocks shared by the worker and local tools: page sources and batching."""

from docqa_core.ingestion.embedding import embedding_text
from docqa_core.ingestion.pages import (
    LINES_PER_PAGE,
    PDF,
    TEXT_TYPES,
    PageSource,
    batches,
    detect_media_type,
    open_pages,
)

__all__ = [
    "LINES_PER_PAGE",
    "PDF",
    "TEXT_TYPES",
    "PageSource",
    "batches",
    "detect_media_type",
    "embedding_text",
    "open_pages",
]
