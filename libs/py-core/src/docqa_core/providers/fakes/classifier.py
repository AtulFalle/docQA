"""A keyword injection classifier for tests and runs without the ONNX model."""

from collections.abc import Mapping, Sequence

from docqa_core.providers.classifier import classifiers


@classifiers.register("fake")
class FakeClassifier:
    """Scores a text with the highest probability among ``scores`` keys found in it (any case).

    With no ``scores`` every text scores 0, so the rules decide alone.
    """

    def __init__(self, *, scores: Mapping[str, float] | None = None) -> None:
        """Keep the keyword probabilities."""
        self._scores = {key.casefold(): value for key, value in (scores or {}).items()}
        self.calls: list[tuple[str, ...]] = []

    @property
    def model(self) -> str:
        """The fake's name."""
        return "fake-classifier"

    def score(self, texts: Sequence[str]) -> list[float]:
        """Return the keyword probability of each text."""
        self.calls.append(tuple(texts))
        return [
            max((p for key, p in self._scores.items() if key in text.casefold()), default=0.0)
            for text in texts
        ]
