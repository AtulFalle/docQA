"""An embedding model served by vLLM's pooling runner (``/v1/embeddings``)."""

from collections.abc import Mapping

from pydantic import JsonValue

from docqa_core.domain.errors import ConfigError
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

    ``document_priority`` is sent as vLLM's ``priority`` on ingest batches (lower runs first;
    questions always use 0), so a large upload does not hold up the embedding of a question.
    It needs the server started with ``--scheduling-policy priority``; leave it at 0 otherwise,
    because vLLM refuses priorities it cannot schedule.
    """

    def __init__(  # noqa: PLR0913 - keyword-only provider settings, built from config
        self,
        *,
        model: str = DEFAULT_MODEL,
        dimension: int = DEFAULT_DIMENSION,
        document_prefix: str = "",
        query_prefix: str = "",
        document_priority: int = 0,
        connection: Mapping[str, JsonValue] | None = None,
        http: ProviderHttp | None = None,
    ) -> None:
        """Configure the model, vector size and server.

        Raises:
            ConfigError: If ``dimension`` is out of range, ``document_priority`` is negative or
                the connection settings are invalid.
        """
        if document_priority < 0:
            raise ConfigError(f"{LABEL} embedder: document_priority must not be negative")
        self._document_priority = document_priority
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

    def _payload(self, inputs: list[str], *, documents: bool) -> dict[str, object]:
        payload = super()._payload(inputs, documents=documents)
        if documents and self._document_priority:
            payload["priority"] = self._document_priority
        return payload
