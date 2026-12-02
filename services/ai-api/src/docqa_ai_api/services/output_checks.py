"""Output checks on every answer (Discussion #179, G6, layer L5).

``strip_links`` removes what could render as a link or image: markdown link and image
destinations (``[text](url)`` keeps ``[text]``, so ``[1](url)`` stays a citation), reference
definitions pointing at a path, ``<a>`` and ``<img>`` tags, and bare ``scheme://`` or ``www.``
URLs. ``echoes`` finds a long verbatim run (``ECHO_WORDS`` words) of a reference text such as
the system prompt. ``StreamFilter`` applies the link filter to streamed text.
"""

import re
from collections.abc import Iterator
from functools import cache

from opentelemetry.metrics import Counter

from docqa_core.telemetry import get_meter

ECHO_WORDS = 8
ACTION_LINK_STRIPPED = "link_stripped"
ACTION_ECHO_ABSTAINED = "echo_abstained"
_NOT_URL = r"\s<>()\[\]\"'"
_URL = rf"\b(?:[a-z][a-z0-9+.-]*://|www\.)(?:[^{_NOT_URL}]*[^.,;:!?{_NOT_URL}])?"
_LINK_RULES = (
    (re.compile(r"\]\([^)]*\)"), "]"),
    (re.compile(r"^[ \t]*\[[^\]\n]*\]:[ \t]*(?:<[^>\n]*>|/\S*)", re.MULTILINE), ""),
    (re.compile(r"</?(?:a|img)\b[^>]*>", re.IGNORECASE), ""),
    (re.compile(_URL, re.IGNORECASE), ""),
)
_LINK_MARKS = ("](", "]:", "<", "://")
_WORD = re.compile(r"\w+")

type Shingles = frozenset[tuple[str, ...]]


def strip_links(text: str) -> tuple[str, int]:
    """Return ``text`` without links or images, and how many were removed."""
    removed = 0
    if not any(mark in text for mark in _LINK_MARKS) and "www." not in text.lower():
        return text, removed  # the common case: a few substring scans instead of four regexes
    for pattern, replacement in _LINK_RULES:
        text, count = pattern.subn(replacement, text)
        removed += count
    return text, removed


def shingles(text: str) -> Shingles:
    """Every run of ``ECHO_WORDS`` consecutive lower-cased words in ``text``."""
    return frozenset(_runs(_words(text)))


def echoes(text: str, reference: Shingles) -> bool:
    """Whether ``text`` repeats ``ECHO_WORDS`` or more consecutive words of the reference."""
    return not reference.isdisjoint(_runs(_words(text)))


def record(action: str, count: int = 1) -> None:
    """Count an L5 action (``ACTION_LINK_STRIPPED`` or ``ACTION_ECHO_ABSTAINED``)."""
    _actions().add(count, {"action": action})


class StreamFilter:
    """Release streamed text only as the growing prefix of its link-free, echo-free form.

    Text is held back up to the last whitespace (a URL never contains whitespace, so none is
    cut in half). When filtering would change text already sent, or the text echoes the
    reference, nothing more is released; the final checked answer replaces the stream anyway.
    """

    def __init__(self, reference: Shingles) -> None:
        """Filter against ``reference`` (the system prompt's shingles)."""
        self._reference = reference
        self._raw = ""
        self._cut = 0
        self._sent = ""
        self._tail: list[str] = []  # the last words sent, to find an echo across releases
        self._closed = False

    def push(self, text: str) -> str:
        """Add model text; return what can be sent now (possibly empty)."""
        self._raw += text
        return self._release(max(map(self._raw.rfind, " \n\t")) + 1)

    def flush(self) -> str:
        """Return what is left to send once the model has finished."""
        return self._release(len(self._raw))

    def _release(self, cut: int) -> str:
        if self._closed or cut == self._cut:
            return ""
        self._cut = cut
        safe, _ = strip_links(self._raw[:cut])
        released = safe[len(self._sent) :]
        words = self._tail + _words(released)
        if not safe.startswith(self._sent) or not self._reference.isdisjoint(_runs(words)):
            self._closed = True
            return ""
        self._sent, self._tail = safe, words[1 - ECHO_WORDS :]
        return released


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _runs(words: list[str]) -> Iterator[tuple[str, ...]]:
    return zip(*(words[i:] for i in range(ECHO_WORDS)), strict=False)


@cache
def _actions() -> Counter:
    return get_meter("docqa.ai_api").create_counter(
        "docqa.answer.output_checks",
        unit="{action}",
        description="L5 output-check actions on answers: links stripped, echoes abstained.",
    )
