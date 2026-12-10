"""An embedding model served by vLLM's pooling runner (``/v1/embeddings``)."""

from collections.abc import Mapping

from pydantic import JsonValue

from docqa_core.providers._http import ProviderHttp, parse_connection
from docqa_core.providers.openai_compat.embedder import OpenAICompatEmbedder
from docqa_core.providers.retrieval import embedders
from docqa_core.providers.vllm._served import LABEL

DEFAULT_BASE_URL = "http://localhost:8011/v1"
DEFAULT_MODEL = "nomic-embed-text"
DEFAULT_DIMENSION = 768


@embedders.register("vllm")
class VLLMEmbedder(OpenAICompatEmbedder):
    """Embeds text through a vLLM server running an embedding model.

    Serve a model from vLLM's supported embedding list (Nomic BERT, BGE, E5, GTE...) and give
    ``model`` its served name. Keep the ``dimension`` and task prefixes of the model (Nomic:
    ``"search_document: "`` and ``"search_query: "``); changing models means a reindex
    (ADR 0006).
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        dimension: int = DEFAULT_DIMENSION,
        document_prefix: str = "",
        query_prefix: str = "",
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model, vector size and server.

        Raises:
            ConfigError: If ``dimension`` is out of range or the connection settings are invalid.
        """
        super().__init__(
            model=model,
            dimension=dimension,
            document_prefix=document_prefix,
            query_prefix=query_prefix,
            http=http
            or ProviderHttp(
                parse_connection(connection, label=LABEL, default_base_url=DEFAULT_BASE_URL),
                label=LABEL,
            ),
        )
