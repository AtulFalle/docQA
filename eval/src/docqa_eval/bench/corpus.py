"""Synthetic benchmark documents: text PDFs of any size, without a PDF library.

Pages hold numbered sections of plausible prose, built deterministically from a seed, so two
runs with the same seed produce the same text. Each document also carries a ``tag`` (for
example the run id) in its first line, so re-running never trips the duplicate-upload rule.
"""

import random
from collections.abc import Iterator

_TEXT = (
    "policy employee leave contract notice period clause party agreement payment invoice "
    "quarter revenue forecast risk control audit report section schedule annex term renewal "
    "obligation confidential information data processing security incident response owner "
    "approval budget project milestone delivery acceptance warranty liability insurance claim "
    "training onboarding review performance objective salary benefit pension holiday sick "
    "travel expense reimbursement procurement supplier order shipment inventory warehouse "
)
WORDS = tuple(_TEXT.split())
LINES_PER_PAGE = 40
WORDS_PER_LINE = 12


def page_texts(pages: int, *, seed: int, tag: str) -> Iterator[list[str]]:
    """Yield ``pages`` pages, each a list of text lines; a heading starts every fifth page."""
    rng = random.Random(seed)  # noqa: S311 - synthetic text, not security
    for number in range(1, pages + 1):
        lines: list[str] = []
        if number == 1:
            lines.append(f"Benchmark document {tag}")
        if number % 5 == 1:
            lines.append(f"Section {number // 5 + 1}: {' '.join(rng.sample(WORDS, 3)).title()}")
        while len(lines) < LINES_PER_PAGE:
            words = [rng.choice(WORDS) for _ in range(WORDS_PER_LINE)]
            lines.append(" ".join(words).capitalize() + ".")
        yield lines


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _content(lines: list[str]) -> bytes:
    body = ["BT /F1 10 Tf 12 TL 56 760 Td"]
    body.extend(f"({_escape(line)}) Tj T*" for line in lines)
    body.append("ET")
    return "\n".join(body).encode("latin-1", "replace")


def make_pdf(pages: int, *, seed: int = 7, tag: str = "") -> bytes:
    """A valid text PDF with ``pages`` pages of extractable text (Helvetica, 40 lines each)."""
    return pdf_from_streams([_content(lines) for lines in page_texts(pages, seed=seed, tag=tag)])


def pdf_from_streams(streams: list[bytes]) -> bytes:
    """A valid PDF with one content stream per page (font /F1 is Helvetica, page 612 x 792)."""
    count = len(streams)
    font_id = 3 + 2 * count
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(count))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
    ]
    for i, content in enumerate(streams):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def make_text(pages: int, *, seed: int, tag: str) -> bytes:
    """A small plain-text document with ``pages`` page-sized blocks (fast to ingest in bulk)."""
    blocks = ("\n".join(lines) for lines in page_texts(pages, seed=seed, tag=tag))
    return "\n\n".join(blocks).encode()
