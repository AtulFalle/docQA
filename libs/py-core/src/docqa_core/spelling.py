"""Spelling correction of questions (Discussion #179, G8): SymSpell, edit distance up to 2.

Keyword search misses a misspelt word, so a question's unknown words are corrected towards the
tenant's vocabulary (counted at ingest by ``vocabulary``) and an English dictionary (the
frequency list shipped with ``symspellpy``, MIT). SymSpell's symmetric-delete index finds every
candidate within the edit distance in well under a millisecond per word.

A word is left alone when it is known (in either vocabulary), has fewer than four letters, holds
a digit, or looks like a name or acronym (a capital letter anywhere but at the start of the
question). Words under seven letters allow one edit, longer ones two. Among the closest
candidates the tenant's most frequent term wins, then the most frequent English word.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from functools import cache
from importlib import resources

from symspellpy import SymSpell, Verbosity

MAX_DISTANCE = 2
MIN_LENGTH = 4
LONG_WORD = 7
"""Letters from which a word may be two edits away from its correction."""
TERM_LENGTHS = range(3, 41)
"""Lengths of the words kept in a tenant's vocabulary."""
_PREFIX = 7
_DICTIONARY = "frequency_dictionary_en_82_765.txt"
_WORD = re.compile(r"[^\W_]+")


def vocabulary(texts: Iterable[str]) -> Counter[str]:
    """How many of ``texts`` hold each word (lower-cased, letters only, 3 to 40 of them)."""
    counts: Counter[str] = Counter()
    for text in texts:
        counts.update(
            {w for w in _WORD.findall(text.lower()) if w.isalpha() and len(w) in TERM_LENGTHS}
        )
    return counts


@cache
def english() -> SymSpell:
    """The English dictionary index, built once per process (about two seconds)."""
    index = SymSpell(max_dictionary_edit_distance=MAX_DISTANCE, prefix_length=_PREFIX)
    with resources.as_file(resources.files("symspellpy") / _DICTIONARY) as path:
        index.load_dictionary(path, term_index=0, count_index=1)
    return index


class Speller:
    """Corrects the unknown words of questions against one tenant's vocabulary and English."""

    def __init__(self, terms: Mapping[str, int], *, dictionary: SymSpell | None = None) -> None:
        """Index ``terms`` (word to frequency) that the dictionary (default: English) lacks."""
        self._terms = terms
        self._dictionary = dictionary or english()
        self._known: Mapping[str, int] = self._dictionary.words
        self._local = SymSpell(max_dictionary_edit_distance=MAX_DISTANCE, prefix_length=_PREFIX)
        for term, count in terms.items():
            if term not in self._known:
                self._local.create_dictionary_entry(term, count)

    def correct(self, question: str) -> str:
        """``question`` with each correctable word replaced by its best candidate."""
        return _WORD.sub(self._replace, question)

    def _replace(self, match: re.Match[str]) -> str:
        word = match.group()
        lower = word.lower()
        if _protected(word, at_start=match.start() == 0) or self._is_known(lower):
            return word
        best = self._best(lower)
        if best is None:
            return word
        return best.capitalize() if word[0].isupper() else best

    def _is_known(self, word: str) -> bool:
        return word in self._terms or word in self._known

    def _best(self, word: str) -> str | None:
        limit = MAX_DISTANCE if len(word) >= LONG_WORD else 1
        found = [
            *self._dictionary.lookup(word, Verbosity.CLOSEST, limit),
            *self._local.lookup(word, Verbosity.CLOSEST, limit),
        ]
        if not found:
            return None
        nearest = min(s.distance for s in found)
        best = max(
            (s for s in found if s.distance == nearest),
            key=lambda s: (self._terms.get(s.term, 0), s.count),
        )
        return str(best.term)


def _protected(word: str, *, at_start: bool) -> bool:
    """Too short, holds a digit, or looks like a name or acronym."""
    if len(word) < MIN_LENGTH or not word.isalpha():
        return True
    return word[1:] != word[1:].lower() or (word[0].isupper() and not at_start)
