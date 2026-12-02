"""An ONNX prompt-injection classifier: ``protectai/deberta-v3-base-prompt-injection-v2``.

Decided in Discussion #179 (Apache-2.0). Add ``docqa_core.providers.onnx_classifier`` to
``plugins`` and set ``providers.classifier`` to
``{name: onnx, params: {model_dir: /models/prompt-injection}}``. ``model_dir`` holds the
model's ``onnx`` export: ``model.onnx``, ``tokenizer.json`` and ``config.json`` (its
``id2label`` names the ``INJECTION`` class). Texts are cut to ``max_tokens`` and scored in
batches of ``batch_size`` on the CPU.
"""

import json
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from docqa_core.domain.errors import ConfigError
from docqa_core.providers.classifier import classifiers

_INJECTION = "INJECTION"
_MODEL_NAME = "deberta-v3-base-prompt-injection-v2"


@classifiers.register("onnx")
class OnnxClassifier:
    """Runs the injection model with ONNX Runtime; see the module docstring."""

    def __init__(
        self,
        *,
        model_dir: str,
        max_tokens: int = 512,
        batch_size: int = 16,
        threads: int = 2,
    ) -> None:
        """Load the tokenizer and the model.

        Raises:
            ConfigError: If a model file is missing or the labels have no INJECTION class.
        """
        root = Path(model_dir)
        files = {name: root / name for name in ("model.onnx", "tokenizer.json", "config.json")}
        if missing := [name for name, path in files.items() if not path.is_file()]:
            raise ConfigError(f"onnx classifier: {', '.join(missing)} not found in {root}")
        labels = json.loads(files["config.json"].read_text(encoding="utf-8")).get("id2label", {})
        positive = [int(i) for i, label in labels.items() if str(label).upper() == _INJECTION]
        if not positive:
            raise ConfigError(f"onnx classifier: no {_INJECTION} label in config.json")
        self._positive = positive[0]
        self._tokenizer = Tokenizer.from_file(str(files["tokenizer.json"]))
        self._tokenizer.enable_truncation(max_length=max_tokens)
        self._tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        self._session = ort.InferenceSession(
            str(files["model.onnx"]), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._batch_size = batch_size

    @property
    def model(self) -> str:
        """The model's name."""
        return _MODEL_NAME

    def score(self, texts: Sequence[str]) -> list[float]:
        """Return the INJECTION probability of each text."""
        scores: list[float] = []
        for start in range(0, len(texts), self._batch_size):
            scores.extend(self._batch(list(texts[start : start + self._batch_size])))
        return scores

    def _batch(self, texts: list[str]) -> list[float]:
        encodings = self._tokenizer.encode_batch(texts)
        feed = {
            "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
        }
        (logits,) = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[
            :1
        ]
        values = np.asarray(logits, dtype=np.float64)
        shifted = np.exp(values - values.max(axis=1, keepdims=True))
        probabilities = shifted / shifted.sum(axis=1, keepdims=True)
        return [float(p) for p in probabilities[:, self._positive]]
