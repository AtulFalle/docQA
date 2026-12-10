"""Find the model name a vLLM server serves, once per provider (``model: auto``)."""

import asyncio

from pydantic import BaseModel, Field

from docqa_core.domain.errors import ConfigError
from docqa_core.providers._http import ProviderHttp

AUTO_MODEL = "auto"
LABEL = "vllm"
_MODELS_PATH = "/models"


class _Model(BaseModel):
    id: str


class _Models(BaseModel):
    data: list[_Model] = Field(default_factory=list)


async def served_model(http: ProviderHttp, wanted: str) -> str:
    """The model name to send: ``wanted`` if the server serves it, its only model for ``auto``.

    Raises:
        ConfigError: If the server does not serve ``wanted``, or serves several models and
            ``wanted`` is ``auto``. The message lists what it serves.
        ProviderError: If the server cannot be reached.
    """
    served = [model.id for model in (await http.get(_MODELS_PATH, _Models)).data]
    if wanted == AUTO_MODEL and len(served) == 1:
        return served[0]
    if wanted in served:
        return wanted
    listed = ", ".join(served) or "none"
    if wanted == AUTO_MODEL:
        raise ConfigError(f"{LABEL} at {http.base_url} serves {listed}: set model to one of them")
    raise ConfigError(f"{LABEL} at {http.base_url} does not serve {wanted!r}; it serves {listed}")


class ServedModel:
    """Checks the configured model against ``/v1/models`` on first use and keeps the answer.

    A failed check (server down, wrong name) is not kept, so the next request tries again.
    """

    def __init__(self, http: ProviderHttp, wanted: str) -> None:
        """Ask ``http``'s server for ``wanted`` (or ``auto``) when ``name`` is first awaited."""
        self._http = http
        self._wanted = wanted
        self._name: str | None = None
        self._lock = asyncio.Lock()

    async def name(self) -> str:
        """The served model name to put in requests."""
        if self._name is not None:
            return self._name
        async with self._lock:
            if self._name is None:
                self._name = await served_model(self._http, self._wanted)
            return self._name
