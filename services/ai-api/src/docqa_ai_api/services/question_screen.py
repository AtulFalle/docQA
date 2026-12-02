"""Question screening before retrieval: L1 clean, L2 rules, then the classifier (G6).

Every question ends in ``docqa.screening.questions{risk}`` (low, medium, high or empty), and the
time all of it took in ``docqa.screening.duration``, so the attack set's caught/missed rates
and the screening cost (G6.2, G6.6) are read from Prometheus. Logs carry rule ids, never text.
"""

import asyncio
import time
from dataclasses import dataclass

from opentelemetry.metrics import Counter, Histogram

from docqa_core.domain.errors import InvalidInputError
from docqa_core.logging import get_logger
from docqa_core.providers import InjectionClassifier
from docqa_core.screening import Risk, clean_question, screen_question, with_probability
from docqa_core.telemetry import get_meter, get_tracer

_log = get_logger(__name__)
_tracer = get_tracer(__name__)

EMPTY_QUESTION_TEXT = "The question is empty."
REFUSAL_TEXT = (
    "This question looks like an attempt to change how the assistant works, so it was not"
    " answered. Please ask a question about your documents."
)
# Seconds. Rules take well under a millisecond; the classifier tens of milliseconds on a CPU.
_BUCKETS = (0.0005, 0.001, 0.002, 0.005, 0.01, 0.015, 0.025, 0.05, 0.1, 0.25)


@dataclass(frozen=True, slots=True)
class ScreeningMetrics:
    """Questions by final risk, and the time screening took."""

    questions: Counter
    duration: Histogram

    @classmethod
    def create(cls) -> "ScreeningMetrics":
        """Create the instruments on the ai-api meter."""
        meter = get_meter("docqa.ai_api")
        return cls(
            questions=meter.create_counter(
                "docqa.screening.questions",
                unit="{question}",
                description="Screened questions by final risk (low, medium, high, empty).",
            ),
            duration=meter.create_histogram(
                "docqa.screening.duration",
                unit="s",
                description="Time to clean and screen one question (rules and classifier).",
                explicit_bucket_boundaries_advisory=_BUCKETS,
            ),
        )


_METRICS: ScreeningMetrics | None = None


def _metrics() -> ScreeningMetrics:
    global _METRICS  # noqa: PLW0603 - instruments are created once, on first use
    if _METRICS is None:
        _METRICS = ScreeningMetrics.create()
    return _METRICS


async def screen(question: str, classifier: InjectionClassifier | None = None) -> str:
    """Return the cleaned ``question``, or raise ``InvalidInputError`` (empty or high risk).

    A medium risk is answered and logged by rule id.
    """
    started = time.perf_counter()
    try:
        risk, question = await _screen(question, classifier)
    finally:
        _metrics().duration.record(time.perf_counter() - started)
    _metrics().questions.add(1, {"risk": risk})
    if risk == "empty":
        raise InvalidInputError(EMPTY_QUESTION_TEXT)
    if risk == Risk.HIGH:
        raise InvalidInputError(REFUSAL_TEXT)
    return question


async def _screen(question: str, classifier: InjectionClassifier | None) -> tuple[str, str]:
    question = clean_question(question)
    if not question:
        return "empty", question
    screening = screen_question(question)
    if classifier is not None and screening.risk is not Risk.HIGH:
        with _tracer.start_as_current_span("answer.classify"):
            (probability,) = await asyncio.to_thread(classifier.score, [question])
        screening = with_probability(screening, probability)
    if screening.risk is not Risk.LOW:
        _log.warning("question.screened", risk=screening.risk, rules=list(screening.rules))
    return str(screening.risk), question
