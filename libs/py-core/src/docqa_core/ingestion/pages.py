"""Page sources: read a stored file a few pages at a time, so memory stays flat at any size.

A page source knows its page count up front and returns pages on request, numbered from 1.
Ingestion reads 50 pages per batch (ADR 0006 §8), so a 1 GiB, 5,000-page file never sits in
memory as text. PDFs are read with pypdf one page at a time. Text and Markdown are indexed by
byte offset once, then read page by page.
"""

import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

from pypdf import PageObject, PdfReader
from pypdf.constants import PageAttributes
from pypdf.errors import PdfReadError
from pypdf.generic import ArrayObject, IndirectObject, RectangleObject

from docqa_core.domain.documents import ParsedPage
from docqa_core.domain.errors import DocumentRejectedError, InvalidInputError
from docqa_core.value_sets import RejectionReason

PDF = "application/pdf"
TEXT_TYPES = frozenset({"text/plain", "text/markdown"})
# Text without page markers or form feeds is split every this many lines, so citations still
# point at a page.
LINES_PER_PAGE = 60
_PDF_MAGIC = b"%PDF-"
_SNIFF_BYTES = 8192
# PDF text drawn smaller than this (points, after scaling) cannot be read: it is hidden text.
MIN_VISIBLE_FONT = 1.0
_PAGE_MARKER = re.compile(rb"^[ \t]*<!--\s*page:\s*(\d+)\s*-->[ \t]*\r?$")
_FORM_FEED = b"\f"


class PageSource(Protocol):
    """A stored file, readable a few pages at a time."""

    @property
    def page_count(self) -> int:
        """Number of pages."""

    def read(self, first: int, last: int) -> list[ParsedPage]:
        """Return pages ``first`` to ``last`` inclusive (1-based), in order."""

    def close(self) -> None:
        """Release the file."""


def detect_media_type(head: bytes, declared: str) -> str | None:
    """The real type of a file from its first bytes, or None when it is not an accepted type.

    PDFs are recognised by their magic bytes whatever was declared. A file declared as text or
    Markdown must look like UTF-8 text (no NUL bytes); it keeps its declared type.
    """
    if head.startswith(_PDF_MAGIC):
        return PDF
    declared_base = declared.split(";", 1)[0].strip().lower()
    if declared_base not in TEXT_TYPES or b"\x00" in head[:_SNIFF_BYTES]:
        return None
    try:
        head[:_SNIFF_BYTES].decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character may be cut at the sniff boundary; only fail on a real error.
        if exc.start < len(head[:_SNIFF_BYTES]) - 3:
            return None
    return declared_base


def open_pages(path: Path, media_type: str) -> PageSource:
    """Open a stored file as a page source.

    Raises:
        DocumentRejectedError: If the file is encrypted or not readable as ``media_type``.
    """
    if media_type == PDF:
        return PdfPages(path)
    if media_type in TEXT_TYPES:
        return TextPages(path)
    raise DocumentRejectedError(RejectionReason.UNSUPPORTED_TYPE, f"cannot read {media_type}")


class PdfPages:
    """A PDF read one page at a time. Text extraction only; scanned pages need OCR (later)."""

    def __init__(self, path: Path) -> None:
        """Open the PDF and read its page tree.

        Raises:
            DocumentRejectedError: If it is encrypted or damaged beyond reading.
        """
        try:
            self._reader = PdfReader(path)
            if self._reader.is_encrypted:
                raise DocumentRejectedError(RejectionReason.ENCRYPTED, "the PDF is encrypted")
            self._count = len(self._reader.pages)
        except PdfReadError as exc:
            raise DocumentRejectedError(
                RejectionReason.UNSUPPORTED_TYPE, "the PDF could not be read"
            ) from exc

    @property
    def page_count(self) -> int:
        """Number of pages in the PDF."""
        return self._count

    def read(self, first: int, last: int) -> list[ParsedPage]:
        """Extract the text of pages ``first`` to ``last``."""
        _check_range(first, last, self._count)
        pages = []
        for number in range(first, last + 1):
            page = self._reader.pages[number - 1]
            text, hidden = _extract(page)
            pages.append(ParsedPage(number, text, hidden))
            self._forget_contents(page)
        return pages

    def _forget_contents(self, page: PageObject) -> None:
        """Drop the page's parsed content streams from the reader's object cache.

        pypdf keeps every object it resolves; without this, memory grows with pages read.
        """
        if PageAttributes.CONTENTS not in page:
            return
        contents = page.raw_get(PageAttributes.CONTENTS)
        refs = [contents]
        resolved = contents.get_object()
        if isinstance(resolved, ArrayObject):
            refs.extend(resolved)  # iterating the list gives the raw references
        for ref in refs:
            if isinstance(ref, IndirectObject):
                self._reader.resolved_objects.pop((ref.generation, ref.idnum), None)

    def close(self) -> None:
        """Close the underlying file."""
        self._reader.close()


def _extract(page: PageObject) -> tuple[str, bool]:
    """The page's text, and whether any of it is invisible: tiny, or drawn off the page.

    Only position and size are checked; white or clipped text and render mode 3 are not
    (OCR layers use render mode 3 legitimately).
    """
    # Not page.mediabox: that stores a converted copy in the cached page.
    box = RectangleObject(cast(ArrayObject, page[PageAttributes.MEDIABOX]))
    hidden = False

    def visit(text: str, cm: list[float], tm: list[float], _font: object, font_size: float) -> None:
        nonlocal hidden
        if hidden or not text.strip():
            return
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        scale = math.hypot(tm[2] * cm[0] + tm[3] * cm[2], tm[2] * cm[1] + tm[3] * cm[3])
        on_page = box.left <= x <= box.right and box.bottom <= y <= box.top
        hidden = font_size * scale < MIN_VISIBLE_FONT or not on_page

    text = page.extract_text(visitor_text=visit) or ""
    return text, hidden


class TextPages:
    """UTF-8 text or Markdown, paged like the eval corpus.

    Pages follow ``<!-- page: N -->`` markers (numbered 1, 2, 3, ...) when there are any, else
    form feeds, else every ``LINES_PER_PAGE`` lines. One pass records where each page starts;
    reading a page then decodes only its bytes.
    """

    def __init__(self, path: Path) -> None:
        """Index the file's pages.

        Raises:
            DocumentRejectedError: If it is not UTF-8 text, or its page markers are not
                numbered 1, 2, 3, ... in order.
        """
        self._path = path
        self._starts = _page_starts(path)
        self._size = path.stat().st_size

    @property
    def page_count(self) -> int:
        """Number of pages found."""
        return len(self._starts)

    def read(self, first: int, last: int) -> list[ParsedPage]:
        """Decode pages ``first`` to ``last``, without their page markers or form feeds."""
        _check_range(first, last, self.page_count)
        bounds = [*self._starts, self._size]
        pages = []
        with self._path.open("rb") as handle:
            for number in range(first, last + 1):
                handle.seek(bounds[number - 1])
                raw = handle.read(bounds[number] - bounds[number - 1])
                pages.append(ParsedPage(number, _clean(raw)))
        return pages

    def close(self) -> None:
        """Nothing to release: each read opens the file."""


def _page_starts(path: Path) -> list[int]:
    markers: list[int] = []
    feeds: list[int] = [0]
    lines: list[int] = [0]
    offset = 0
    with path.open("rb") as handle:
        for line_number, line in enumerate(handle, 1):
            _require_utf8(line, offset)
            if _PAGE_MARKER.match(line):
                _check_marker(line, len(markers) + 1)
                markers.append(offset)
            feed = line.find(_FORM_FEED)
            if feed >= 0:
                feeds.append(offset + feed + 1)
            offset += len(line)
            if line_number % LINES_PER_PAGE == 0:
                lines.append(offset)
    if markers:
        return [0, *markers[1:]] if markers[0] > 0 else markers
    if len(feeds) > 1:
        return feeds
    return [start for start in lines if start < offset] or [0]


def _require_utf8(line: bytes, offset: int) -> None:
    try:
        line.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentRejectedError(
            RejectionReason.UNSUPPORTED_TYPE, f"the file is not UTF-8 text (byte {offset})"
        ) from exc


def _check_marker(line: bytes, expected: int) -> None:
    match = _PAGE_MARKER.match(line)
    if match is not None and int(match.group(1)) != expected:
        raise DocumentRejectedError(
            RejectionReason.UNSUPPORTED_TYPE, "page markers must run 1, 2, 3, ... in order"
        )


def _clean(raw: bytes) -> str:
    text = raw.decode("utf-8").replace("\f", "")
    lines = text.splitlines(keepends=True)
    return "".join(line for line in lines if not _PAGE_MARKER.match(line.encode("utf-8")))


def _check_range(first: int, last: int, count: int) -> None:
    if not 1 <= first <= last <= count:
        raise InvalidInputError(f"pages {first}-{last} are outside 1-{count}")


def batches(page_count: int, size: int) -> Sequence[tuple[int, int]]:
    """Page ranges of at most ``size`` pages covering 1 to ``page_count``, in order."""
    return [(start, min(start + size - 1, page_count)) for start in range(1, page_count + 1, size)]
