"""An LLM that routes each request to the fastest model able to answer it (Discussion #179, G5).

Routes are listed smallest and fastest first. A request goes to the first route whose limits it
fits: the question is short and has no "hard question" words, and the prompt plus the output
budget fit the route's context window. The last route takes everything else. If the chosen model
fails, or a stream gives no first token before ``first_token_deadline_s``, the next route answers
(G5.3). Once text has reached the caller, a failure is raised: an answer is never stitched from
two models. The reply's ``model`` names the model that wrote it (G5.4).
"""

import asyncio
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass

from opentelemetry.metrics import Counter
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from docqa_core.domain.errors import (
    ConfigError,
    ContextTooLongError,
    ProviderError,
    ProviderTimeoutError,
)
from docqa_core.domain.llm import LLMDelta, LLMRequest, LLMResponse
from docqa_core.logging import get_logger
from docqa_core.providers.llm import LLMProvider, llms
from docqa_core.telemetry import get_meter
from docqa_core.tokens import estimate_tokens

_log = get_logger(__name__)
# Questions with these words need reasoning across sources: they go past the small model.
_HARD = re.compile(
    r"\b(why|how does|how do|compare|comparison|contrast|difference|differences|explain|"
    r"analy[sz]e|evaluate|summari[sz]e|summary|implications?|trade-?offs?|pros and cons|"
    r"step by step|list all|all the)\b",
    re.IGNORECASE,
)


class _ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    params: dict[str, JsonValue] = Field(default_factory=dict)


class _RouteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    provider: _ProviderConfig
    context_tokens: int = Field(default=8192, ge=256)
    # None: no limit (the last route usually). Otherwise the longest question it takes.
    max_question_words: int | None = Field(default=None, ge=1)
    simple_only: bool = False


@dataclass(frozen=True, slots=True)
class _Route:
    name: str
    llm: LLMProvider
    context_tokens: int
    max_question_words: int | None
    simple_only: bool

    def fits(self, request: LLMRequest, prompt_tokens: int) -> bool:
        if prompt_tokens + request.max_output_tokens > self.context_tokens:
            return False
        words = len(request.question.split())
        if self.max_question_words is not None and words > self.max_question_words:
            return False
        return not (self.simple_only and is_hard(request.question))


def is_hard(question: str) -> bool:
    """Whether ``question`` asks for reasoning across sources rather than a lookup."""
    return bool(_HARD.search(question))


def prompt_tokens(request: LLMRequest) -> int:
    """Estimated input tokens of ``request`` (all messages)."""
    return sum(estimate_tokens(message.content) for message in request.messages)


@llms.register("routed")
class RoutedLLM:
    """Routes requests across several LLM providers; see the module docstring.

    ``routes`` is a list of ``{name, provider: {name, params}, context_tokens,
    max_question_words, simple_only}``, smallest model first. The inner providers come from the
    same ``llms`` registry, so their modules must be imported (``plugins``) first.
    """

    def __init__(
        self,
        *,
        routes: Sequence[Mapping[str, JsonValue]],
        first_token_deadline_s: float = 3.0,
        counter: Counter | None = None,
    ) -> None:
        """Build the inner providers.

        Raises:
            ConfigError: If there are no routes, a route is malformed, or a provider is unknown.
        """
        if not routes:
            raise ConfigError("routed llm needs at least one route")
        if first_token_deadline_s <= 0:
            raise ConfigError("routed llm: first_token_deadline_s must be positive")
        try:
            configs = [_RouteConfig.model_validate(route) for route in routes]
        except ValidationError as exc:
            raise ConfigError(f"routed llm: invalid route: {exc}") from exc
        self.routes = tuple(
            _Route(
                name=config.name,
                llm=llms.create(config.provider.name, **config.provider.params),
                context_tokens=config.context_tokens,
                max_question_words=config.max_question_words,
                simple_only=config.simple_only,
            )
            for config in configs
        )
        self.model = "routed"
        self._deadline_s = first_token_deadline_s
        self._counter = counter or get_meter("docqa.core").create_counter(
            "docqa.llm.routed",
            unit="{request}",
            description="Routed model calls, by route and outcome (ok, fallback, failed).",
        )

    @property
    def context_tokens(self) -> int:
        """The largest context window of any route: the budget a prompt must fit (G5.2)."""
        return max(route.context_tokens for route in self.routes)

    def plan(self, request: LLMRequest) -> list[_Route]:
        """The routes to try, in order: the chosen one first, then the others as fallbacks.

        Raises:
            ContextTooLongError: If the request fits no route's context window.
        """
        tokens = prompt_tokens(request)
        sized = [r for r in self.routes if tokens + request.max_output_tokens <= r.context_tokens]
        if not sized:
            raise ContextTooLongError(
                f"prompt of about {tokens} tokens fits no model (largest {self.context_tokens})"
            )
        chosen = next((r for r in sized if r.fits(request, tokens)), sized[-1])
        return [chosen, *(r for r in sized if r is not chosen)]

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Return the reply of the first route that answers."""
        failure: ProviderError | None = None
        for attempt, route in enumerate(self.plan(request)):
            try:
                response = await route.llm.generate(request)
            except ProviderError as exc:
                failure = self._failed(route, exc)
                continue
            self._count(route, attempt)
            return response
        raise failure or ProviderError("routed llm: no route answered")

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMDelta | LLMResponse]:
        """Stream from the first route that produces a first token in time."""
        failure: ProviderError | None = None
        for attempt, route in enumerate(self.plan(request)):
            events = aiter(route.llm.stream(request))
            try:
                first = await asyncio.wait_for(anext(events), self._deadline_s)
            except TimeoutError:
                failure = self._failed(route, ProviderTimeoutError("no first token in time"))
                await _close(events)
                continue
            except (ProviderError, StopAsyncIteration) as exc:
                error = exc if isinstance(exc, ProviderError) else ProviderError("empty stream")
                failure = self._failed(route, error)
                await _close(events)
                continue
            self._count(route, attempt)
            yield first
            async for event in events:
                yield event
            return
        raise failure or ProviderError("routed llm: no route answered")

    async def aclose(self) -> None:
        """Close every inner provider. Safe to call more than once."""
        for route in self.routes:
            await route.llm.aclose()

    def _count(self, route: _Route, attempt: int) -> None:
        outcome = "ok" if attempt == 0 else "fallback"
        self._counter.add(1, {"route": route.name, "outcome": outcome})

    def _failed(self, route: _Route, exc: ProviderError) -> ProviderError:
        self._counter.add(1, {"route": route.name, "outcome": "failed"})
        _log.warning("llm.route_failed", route=route.name, error=type(exc).__name__)
        return exc


async def _close(events: AsyncIterator[LLMDelta | LLMResponse]) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        try:
            await close()
        except (ProviderError, RuntimeError):
            return
