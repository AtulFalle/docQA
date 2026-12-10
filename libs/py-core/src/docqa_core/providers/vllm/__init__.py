"""vLLM-backed providers. Importing this package registers them under ``"vllm"``.

vLLM serves an OpenAI-compatible API, so these build on ``openai_compat`` and add what only vLLM
offers: the served model is found by asking the server (``model: auto``), and every request is
salted with its ``cache_scope`` so the prefix cache is never shared across tenants.

Add ``docqa_core.providers.vllm`` to ``plugins`` in config, then pick ``vllm`` for
``providers.llm``, ``providers.embedder`` or a route of the ``routed`` LLM.
"""

from docqa_core.providers.vllm.embedder import VLLMEmbedder
from docqa_core.providers.vllm.llm import VLLMLLM, served_model

__all__ = ["VLLMLLM", "VLLMEmbedder", "served_model"]
