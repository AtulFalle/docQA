"""BM25 sparse vectors for keyword search in Qdrant (Discussion #179, G3).

Keyword search runs inside Qdrant, next to the dense vectors, instead of Postgres full text:
Qdrant's inverted index returns the top-k matches without ranking every one, and its ``idf``
modifier weighs each term by how rare it is across the collection. This module turns text into
the term-frequency half of BM25:

- tokens: lower-cased words (Unicode letters and digits; single letters dropped, single digits
  kept, so "clause 7" keeps its number), English stopwords removed, Snowball
  stemmed so "employees" matches "employee";
- index: a stable 31-bit hash of the stemmed term (the same on every machine and run);
- value: ``tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg_len))`` for documents, and 1.0 for
  queries (Qdrant multiplies by IDF at search time).

Documents and queries must go through the same tokenizer, so both sides live here.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import snowballstemmer

K1 = 1.2
B = 0.75
# Typical chunk length in tokens after stopword removal; only sets the length normalisation.
AVG_LEN = 120.0
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_STOP_TEXT = (
    "a about above after again against all am an and any are as at be because been before "
    "being below between both but by can did do does doing down during each few for from "
    "further had has have having he her here hers herself him himself his how i if in into "
    "is it its itself just me more most my myself no nor not now of off on once only or "
    "other our ours ourselves out over own same she should so some such than that the their "
    "theirs them themselves then there these they this those through to too under until up "
    "very was we were what when where which while who whom why will with you your yours "
    "yourself yourselves "
)
_STOPWORDS = frozenset(_STOP_TEXT.split())
_STEMMER = snowballstemmer.stemmer("english")


@dataclass(frozen=True, slots=True)
class SparseVector:
    """Indices and values of the non-zero entries, indices unique and ascending."""

    indices: list[int]
    values: list[float]


@lru_cache(maxsize=65_536)
def _term_id(stem: str) -> int:
    return int.from_bytes(hashlib.blake2b(stem.encode(), digest_size=4).digest(), "big") >> 1


@lru_cache(maxsize=65_536)
def _stem(word: str) -> str:
    return str(_STEMMER.stemWord(word))


def terms(text: str) -> list[str]:
    """The stemmed, stopword-free terms of ``text``, in order."""
    return [
        _stem(word)
        for word in _TOKEN.findall(text.lower())
        if word not in _STOPWORDS and (len(word) > 1 or word.isdigit())
    ]


def _vector(weights: dict[int, float]) -> SparseVector:
    indices = sorted(weights)
    return SparseVector(indices=indices, values=[weights[i] for i in indices])


def encode_document(text: str) -> SparseVector:
    """BM25 term-frequency weights of a chunk's text."""
    stems = terms(text)
    if not stems:
        return SparseVector(indices=[], values=[])
    norm = K1 * (1 - B + B * len(stems) / AVG_LEN)
    weights: dict[int, float] = {}
    for stem, tf in Counter(stems).items():
        term = _term_id(stem)
        # Two stems hashing to one id add up, as a term occurring more often would.
        weights[term] = weights.get(term, 0.0) + tf * (K1 + 1) / (tf + norm)
    return _vector(weights)


def encode_query(text: str) -> SparseVector:
    """One entry per distinct query term, weight 1 (Qdrant applies IDF)."""
    return _vector({_term_id(stem): 1.0 for stem in set(terms(text))})
