"""vLLM-backed providers. Importing this package registers them under ``"vllm"``.

vLLM serves an OpenAI-compatible API, so these build on ``openai_compat`` and add what only vLLM
offers: the served model is found by asking the server (``model: auto``), and every request is
salted with its ``cache_scope`` so the prefix cache is never shared across tenants.

Add ``docqa_core.providers.vllm`` to ``plugins`` in config, then pick ``vllm`` for
``providers.llm``, ``providers.embedder``, ``providers.reranker`` or a route of the ``routed`` LLM.
The prompt-injection classifier stays on ONNX Runtime: vLLM does not run its DeBERTa-v3 model.
"""

from docqa_core.providers.vllm._served import ServedModel, served_model
from docqa_core.providers.vllm.embedder import VLLMEmbedder
from docqa_core.providers.vllm.llm import VLLMLLM
from docqa_core.providers.vllm.reranker import VLLMReranker

__all__ = ["VLLMLLM", "ServedModel", "VLLMEmbedder", "VLLMReranker", "served_model"]
