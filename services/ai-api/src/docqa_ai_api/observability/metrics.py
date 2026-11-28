"""OpenTelemetry instruments for answering. Prometheus sees them as ``docqa_*``.

Names follow ``docs/engineering/observability.md``: ``docqa.answer.duration`` in seconds becomes
``docqa_answer_duration_seconds``; the token counter becomes ``docqa_llm_tokens_total``. Labels
stay low-cardinality: outcome, streamed, model, direction. No tenant, user or document ids.
"""

from dataclasses import dataclass

from opentelemetry.metrics import Counter, Histogram, Meter

from docqa_core.telemetry import get_meter

METER_NAME = "docqa.ai_api"
# Seconds. Answers run from tens of milliseconds (abstain, fake model) to tens of seconds.
LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60)
SOURCE_BUCKETS = (0, 1, 2, 3, 5, 8, 13, 20)


@dataclass(frozen=True, slots=True)
class AnswerMetrics:
    """The instruments one answer records into."""

    duration: Histogram
    time_to_first_token: Histogram
    retrieval_duration: Histogram
    sources: Histogram
    llm_duration: Histogram
    llm_tokens: Counter

    @classmethod
    def create(cls, meter: Meter | None = None) -> "AnswerMetrics":
        """Create the instruments on ``meter``, or on the global ai-api meter."""
        meter = meter or get_meter(METER_NAME)
        return cls(
            duration=meter.create_histogram(
                "docqa.answer.duration",
                unit="s",
                description="Time to answer a question, by outcome.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
            time_to_first_token=meter.create_histogram(
                "docqa.answer.time_to_first_token",
                unit="s",
                description="Streamed answers: time from the request to the first model text.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
            retrieval_duration=meter.create_histogram(
                "docqa.retrieval.duration",
                unit="s",
                description="Time to retrieve and filter the sources for one question.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
            sources=meter.create_histogram(
                "docqa.retrieval.sources",
                unit="{source}",
                description="Sources above min_score handed to the model.",
                explicit_bucket_boundaries_advisory=SOURCE_BUCKETS,
            ),
            llm_duration=meter.create_histogram(
                "docqa.llm.duration",
                unit="s",
                description="Time of one model call, by model.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
            llm_tokens=meter.create_counter(
                "docqa.llm.tokens",
                unit="{token}",
                description="Model tokens, by model and direction (input or output).",
            ),
        )
