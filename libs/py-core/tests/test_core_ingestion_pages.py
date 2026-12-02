"""Page sources: read files a batch of pages at a time, with flat memory."""

import gc
import tracemalloc
import uuid
from pathlib import Path

import pytest
from pdf_testing import make_pdf
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, NameObject

from docqa_core.domain import Document, DocumentRejectedError
from docqa_core.ingestion import (
    LINES_PER_PAGE,
    PDF,
    batches,
    detect_media_type,
    embedding_text,
    open_pages,
)
from docqa_core.providers.fakes import ParagraphChunker
from docqa_core.value_sets import RejectionReason

DOC = Document(id=uuid.uuid4(), tenant_id=uuid.uuid4(), version_id=uuid.uuid4(), title="t")


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_detect_media_type_trusts_magic_bytes_over_the_declared_type() -> None:
    assert detect_media_type(b"%PDF-1.7 ...", "text/plain") == PDF
    assert detect_media_type(b"# Notes\nhello", "text/markdown; charset=utf-8") == "text/markdown"
    assert detect_media_type(b"\x89PNG\r\n", "application/pdf") is None
    assert detect_media_type(b"abc\x00def", "text/plain") is None
    assert detect_media_type(b"\xff\xfe\xfa not utf-8 at all", "text/plain") is None
    # A multi-byte character cut at the end of the sniffed head is still text.
    assert detect_media_type("ab€".encode()[:-1], "text/plain") == "text/plain"


def test_text_pages_follow_page_markers(tmp_path: Path) -> None:
    text = "Intro\n<!-- page: 1 -->\nOne\n<!-- page: 2 -->\nTwo\n"
    source = open_pages(write(tmp_path, "a.md", text.encode()), "text/markdown")

    assert source.page_count == 2
    pages = source.read(1, 2)
    assert [p.number for p in pages] == [1, 2]
    assert pages[0].text == "Intro\nOne\n"
    assert pages[1].text == "Two\n"


def test_text_pages_split_on_form_feeds(tmp_path: Path) -> None:
    source = open_pages(write(tmp_path, "a.txt", b"one\fTwo\nlines\fthree"), "text/plain")

    assert source.page_count == 3
    assert [p.text for p in source.read(2, 3)] == ["Two\nlines", "three"]


def test_text_without_markers_is_paged_by_lines(tmp_path: Path) -> None:
    lines = "".join(f"line {i}\n" for i in range(LINES_PER_PAGE * 2 + 5))
    source = open_pages(write(tmp_path, "a.txt", lines.encode()), "text/plain")

    assert source.page_count == 3
    assert source.read(3, 3)[0].text.startswith(f"line {LINES_PER_PAGE * 2}\n")


def test_text_with_markers_out_of_order_is_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, "a.md", b"<!-- page: 1 -->\na\n<!-- page: 3 -->\nb\n")
    with pytest.raises(DocumentRejectedError) as caught:
        open_pages(path, "text/markdown")
    assert caught.value.reason is RejectionReason.UNSUPPORTED_TYPE


def test_non_utf8_text_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(DocumentRejectedError):
        open_pages(write(tmp_path, "a.txt", b"ok\n\xff\xfe broken\n"), "text/plain")


def test_pdf_pages_extract_text_page_by_page(tmp_path: Path) -> None:
    path = write(tmp_path, "a.pdf", make_pdf(["Alpha (one)", "Beta", "Gamma"]))
    source = open_pages(path, PDF)

    assert source.page_count == 3
    pages = source.read(2, 3)
    assert [p.number for p in pages] == [2, 3]
    assert "Beta" in pages[0].text
    assert "Alpha (one)" in source.read(1, 1)[0].text
    source.close()


def test_pdf_pages_with_a_contents_array_or_none_are_read(tmp_path: Path) -> None:
    writer = PdfWriter(clone_from=write(tmp_path, "one.pdf", make_pdf(["Split contents"])))
    page = writer.pages[0]
    page[NameObject("/Contents")] = ArrayObject([page.raw_get("/Contents")])
    writer.add_blank_page(612, 792)
    out = tmp_path / "two.pdf"
    writer.write(out)

    source = open_pages(out, PDF)
    pages = source.read(1, 2)
    source.close()

    assert [(p.text, p.hidden_text) for p in pages] == [("Split contents", False), ("", False)]


def test_encrypted_pdf_is_rejected(tmp_path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("secret", algorithm="RC4-128")
    path = tmp_path / "locked.pdf"
    with path.open("wb") as out:
        writer.write(out)

    with pytest.raises(DocumentRejectedError) as caught:
        open_pages(path, PDF)
    assert caught.value.reason is RejectionReason.ENCRYPTED


def test_damaged_pdf_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(DocumentRejectedError) as caught:
        open_pages(write(tmp_path, "bad.pdf", b"%PDF-1.4\nnot really a pdf"), PDF)
    assert caught.value.reason is RejectionReason.UNSUPPORTED_TYPE


def test_unknown_types_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(DocumentRejectedError):
        open_pages(write(tmp_path, "a.bin", b"x"), "image/png")


def test_reading_outside_the_document_is_an_error(tmp_path: Path) -> None:
    source = open_pages(write(tmp_path, "a.txt", b"only one page"), "text/plain")
    with pytest.raises(Exception, match="outside"):
        source.read(1, 2)


def test_batches_cover_every_page_once() -> None:
    assert batches(120, 50) == [(1, 50), (51, 100), (101, 120)]
    assert batches(50, 50) == [(1, 50)]
    assert batches(0, 50) == []


def test_chunking_in_batches_matches_chunking_at_once(tmp_path: Path) -> None:
    text = "".join(
        f"<!-- page: {n} -->\n# Part {n}\n\nParagraph {n} about leave.\n\nMore on page {n}.\n"
        for n in range(1, 8)
    )
    source = open_pages(write(tmp_path, "a.md", text.encode()), "text/markdown")
    chunker = ParagraphChunker()

    whole = chunker.chunk_pages(DOC, source.read(1, source.page_count)).chunks
    pieces = []
    ordinal, headings = 0, ()
    for first, last in batches(source.page_count, 3):
        batch = chunker.chunk_pages(
            DOC, source.read(first, last), first_ordinal=ordinal, headings=headings
        )
        pieces.extend(batch.chunks)
        ordinal, headings = batch.next_ordinal, batch.headings

    assert pieces == list(whole)
    assert pieces[-1].section_path == ("Part 7",)
    assert embedding_text(pieces[-1]).startswith("Part 7\n")


def test_reading_a_large_pdf_in_batches_keeps_memory_flat(tmp_path: Path) -> None:
    """ADR 0006 §8: a 2,000-page PDF read 50 pages at a time stays within a small budget."""
    path = write(
        tmp_path, "big.pdf", make_pdf([f"Page {n} of the handbook." for n in range(1, 2001)])
    )
    source = open_pages(path, PDF)
    assert source.page_count == 2000

    tracemalloc.start()
    peaks = []
    for first, last in batches(source.page_count, 50):
        pages = source.read(first, last)
        assert len(pages) == last - first + 1
        peaks.append(tracemalloc.get_traced_memory()[1])
        # Free the previous batch's unreachable cycles first, so each peak measures memory the
        # reader still holds, not when the garbage collector last ran (it varies across a suite).
        del pages
        gc.collect()
        tracemalloc.reset_peak()
    tracemalloc.stop()
    source.close()

    # The peak while reading a batch must not grow with the number of pages already read.
    assert max(peaks[-5:]) < max(peaks[:5]) * 3
    assert max(peaks) < 64 * 1024 * 1024
