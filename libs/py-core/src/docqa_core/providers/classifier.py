"""The prompt-injection classifier interface and its registry (Discussion #179, G6, L2/L3).

A classifier returns, per text, the probability that it is a prompt injection. It is CPU-bound
and synchronous; async callers run it in a thread. ``docqa_core.screening.with_probability``
combines its result with the pattern rules.
"""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from docqa_core.registry import Registry


@runtime_checkable
class InjectionClassifier(Protocol):
    """Scores texts for prompt injection."""

    @property
    def model(self) -> str:
        """The model name, for logs and metrics."""

    def score(self, texts: Sequence[str]) -> list[float]:
        """Return one probability in ``[0, 1]`` per text, in order."""


classifiers: Registry[InjectionClassifier] = Registry("classifier")
