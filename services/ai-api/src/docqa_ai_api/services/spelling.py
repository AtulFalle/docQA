"""Correct question typos before search (Discussion #179, G8, fast path).

Each tenant gets a ``docqa_core.spelling.Speller`` over its vocabulary (``tenant_terms``,
written at ingest) and the English dictionary. The corrected reading is only used to search and
rerank: it is never shown or returned, so a word from a document the asker cannot read is never
revealed. A tenant's speller is rebuilt when its content revision moves, checked at most every
``REFRESH_S`` seconds so a tenant that uploads all the time does not rebuild on every question.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from opentelemetry.metrics import Counter, Histogram

from docqa_core.domain.access import Principal
from docqa_core.spelling import Speller
from docqa_core.telemetry import get_meter

REFRESH_S = 60.0
MAX_TENANTS = 256
DURATION_BUCKETS = (0.0001, 0.00025, 0.0005, 0.001, 0.002, 0.005, 0.01, 0.025)

Revision = Callable[[Principal], Awaitable[str]]
Terms = Callable[[Principal], Awaitable[dict[str, int]]]


@dataclass(frozen=True, slots=True)
class SpellingMetrics:
    """Correction time (G8.2) and how many questions were corrected."""

    duration: Histogram
    corrected: Counter

    @classmethod
    def create(cls) -> "SpellingMetrics":
        """Create the instruments on the ai-api meter."""
        meter = get_meter("docqa.ai_api")
        return cls(
            duration=meter.create_histogram(
                "docqa.spelling.duration",
                unit="s",
                description="Time to correct one question's spelling.",
                explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
            ),
            corrected=meter.create_counter(
                "docqa.spelling.corrected",
                unit="{question}",
                description="Questions whose search reading differs from what was asked.",
            ),
        )


@dataclass(slots=True)
class _Entry:
    speller: Speller
    revision: str
    checked: float


class QuestionSpeller:
    """Per-tenant spellers, built lazily and kept while the tenant's content is unchanged."""

    def __init__(self, *, revision: Revision, terms: Terms, metrics: SpellingMetrics) -> None:
        """Read a tenant's content revision and vocabulary through the given callables."""
        self._revision = revision
        self._terms = terms
        self._metrics = metrics
        self._entries: dict[UUID, _Entry] = {}
        self._locks: dict[UUID, asyncio.Lock] = {}

    async def correct(self, question: str, *, principal: Principal) -> str:
        """The reading to search with: ``question`` with misspelt words corrected."""
        speller = await self._speller(principal)
        started = time.perf_counter()
        reading = speller.correct(question)
        self._metrics.duration.record(time.perf_counter() - started)
        if reading != question:
            self._metrics.corrected.add(1)
        return reading

    async def _speller(self, principal: Principal) -> Speller:
        tenant = principal.tenant_id
        entry = self._entries.get(tenant)
        if entry and time.monotonic() - entry.checked < REFRESH_S:
            return entry.speller
        async with self._locks.setdefault(tenant, asyncio.Lock()):
            entry = self._entries.get(tenant)
            if entry and time.monotonic() - entry.checked < REFRESH_S:  # refreshed meanwhile
                return entry.speller
            revision = await self._revision(principal)
            if entry and entry.revision == revision:
                entry.checked = time.monotonic()
                return entry.speller
            terms = await self._terms(principal)
            speller = await asyncio.to_thread(Speller, terms)  # the first build loads English
            self._keep(tenant, _Entry(speller, revision, time.monotonic()))
            return speller

    def _keep(self, tenant: UUID, entry: _Entry) -> None:
        self._entries.pop(tenant, None)
        if len(self._entries) >= MAX_TENANTS:  # drop the least recently built tenant
            oldest = next(iter(self._entries))
            del self._entries[oldest]
            self._locks.pop(oldest, None)
        self._entries[tenant] = entry
