"""Ollama-backed providers. Importing this package registers them under ``"ollama"``.

Add ``docqa_core.providers.ollama`` to ``plugins`` in config, then pick ``ollama`` for
``providers.llm`` and/or ``providers.embedder``. CI keeps using the fakes.
"""

from docqa_core.providers.ollama._http import OllamaConnection, OllamaHttp
from docqa_core.providers.ollama.embedder import OllamaEmbedder
from docqa_core.providers.ollama.llm import OllamaLLM

__all__ = ["OllamaConnection", "OllamaEmbedder", "OllamaHttp", "OllamaLLM"]
