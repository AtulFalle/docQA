"""The G8 slow path: the LLM rewrites a question once when retrieval finds nothing good.

The fast path (SymSpell, ``docqa_core.spelling``) runs on every question. Only when no source
scores well does ``Answerer`` ask the model for a cleaner reading and search again; the answer
still uses the user's original question. The rewrite goes through ``screened`` like any
question, and a model failure simply keeps the first results. Requests are short, so the
``routed`` LLM sends them to the small model.
"""

from dataclasses import dataclass, field

from opentelemetry.metrics import Counter

from docqa_core.domain.errors import ProviderError
from docqa_core.domain.llm import LLMRequest, Message, Role
from docqa_core.logging import get_logger
from docqa_core.providers import LLMProvider
from docqa_core.telemetry import get_meter

_log = get_logger(__name__)

REWRITE_PROMPT = """Rewrite the question so a document search can match it.
Fix spelling mistakes. Keep names, numbers and codes exactly as written. Do not answer it.
Reply with the rewritten question only."""
_MAX_OUTPUT_TOKENS = 96
_EXTRA_CHARS = 80


def _paths() -> Counter:
    return get_meter("docqa.ai_api").create_counter(
        "docqa.retrieval.path",
        unit="{question}",
        description="Questions by retrieval path: fast (spelling only) or rewrite (LLM).",
    )


@dataclass(frozen=True, slots=True)
class QuestionRewriter:
    """Asks the LLM for a search-friendly reading of a question."""

    llm: LLMProvider
    paths: Counter = field(default_factory=_paths)

    def count(self, *, weak: bool) -> None:
        """Record which path a question took (G8.4)."""
        self.paths.add(1, {"path": "rewrite" if weak else "fast"})

    async def rewrite(self, question: str, *, cache_scope: str = "") -> str | None:
        """The rewritten question, or ``None`` when the model fails or changes nothing.

        ``cache_scope`` (the tenant) keeps the model server's prompt cache per tenant.
        """
        request = LLMRequest(
            messages=(Message(Role.SYSTEM, REWRITE_PROMPT), Message(Role.USER, question)),
            max_output_tokens=_MAX_OUTPUT_TOKENS,
            question=question,
            cache_scope=cache_scope,
        )
        try:
            response = await self.llm.generate(request)
        except ProviderError as exc:
            _log.warning("question.rewrite_failed", error=type(exc).__name__)
            return None
        text = " ".join(response.text.split()).strip("\"' ")
        text = text[: len(question) + _EXTRA_CHARS]
        if not text or text.casefold() == question.casefold():
            return None
        return text
