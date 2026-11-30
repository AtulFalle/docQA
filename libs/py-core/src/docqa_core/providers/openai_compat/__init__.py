"""Providers for OpenAI-compatible servers (llama.cpp ``llama-server``, vLLM).

Importing this package registers them under ``"openai_compat"``. Add
``docqa_core.providers.openai_compat`` to ``plugins`` in config, then pick ``openai_compat``
for ``providers.llm`` and/or ``providers.embedder``. CI keeps using the fakes.
"""

from docqa_core.providers.openai_compat.embedder import OpenAICompatEmbedder
from docqa_core.providers.openai_compat.llm import OpenAICompatLLM

__all__ = ["OpenAICompatEmbedder", "OpenAICompatLLM"]
