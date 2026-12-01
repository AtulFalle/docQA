"""Redis caches for the question path (Discussion #179, G4).

- ``CachedEmbedder`` wraps the embedder: a repeated question skips the embedding model.
- ``AnswerCache`` stores finished answers. The key holds everything that decides the answer:
  the tenant, the asker's principal set (and whether they are a tenant admin), the cleaned and
  case-folded question, the model and prompt, and the tenant's content revision. Different
  access never shares an entry, and any upload, delete or access change moves the revision.

Redis is an accelerator, never a dependency: a failed lookup is a miss and a failed write is
skipped, so questions keep working while Redis is down.
"""

import array
import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Protocol
from uuid import UUID

from opentelemetry.metrics import Counter
from redis.exceptions import RedisError

from docqa_core.domain.access import Principal
from docqa_core.domain.answers import Answer, Citation
from docqa_core.logging import get_logger
from docqa_core.providers import Embedder
from docqa_core.telemetry import get_meter

log = get_logger(__name__)


class KeyValue(Protocol):
    """The two Redis calls the caches use (``redis.asyncio.Redis`` provides them).

    Returns are ``Any`` because redis-py types them as "awaitable or value"; ``_Store`` awaits
    them and narrows the result.
    """

    def get(self, name: str) -> Any:
        """Return (an awaitable of) the value of ``name``, or None."""

    def set(self, name: str, value: bytes, *, ex: int) -> Any:
        """Store ``value`` under ``name`` for ``ex`` seconds."""


def lookups_counter() -> Counter:
    """``docqa.cache.lookups``, labelled by cache (answer, embedding) and result (hit, miss)."""
    return get_meter("docqa.ai_api").create_counter(
        "docqa.cache.lookups", unit="{lookup}", description="Cache lookups by cache and result."
    )


@dataclass(frozen=True, slots=True)
class _Store:
    redis: KeyValue
    ttl_s: int
    name: str
    lookups: Counter

    async def get(self, key: str) -> bytes | None:
        try:
            raw = await self.redis.get(key)
            value = raw if isinstance(raw, bytes) else None
        except RedisError:
            log.warning("cache.unavailable", cache=self.name)
            value = None
        self.lookups.add(1, {"cache": self.name, "result": "hit" if value else "miss"})
        return value

    async def put(self, key: str, value: bytes) -> None:
        try:
            await self.redis.set(key, value, ex=self.ttl_s)
        except RedisError:
            log.warning("cache.unavailable", cache=self.name)


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


class CachedEmbedder:
    """An ``Embedder`` whose query embeddings are cached; document embeddings are not."""

    def __init__(self, inner: Embedder, redis: KeyValue, *, ttl_s: int, lookups: Counter) -> None:
        """Cache ``inner``'s query embeddings in ``redis`` for ``ttl_s`` seconds."""
        self._inner = inner
        self._store = _Store(redis, ttl_s, "embedding", lookups)

    @property
    def model(self) -> str:
        """The wrapped embedder's model."""
        return self._inner.model

    @property
    def dimension(self) -> int:
        """The wrapped embedder's vector length."""
        return self._inner.dimension

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed documents without caching (each is embedded once, at ingest)."""
        return await self._inner.embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        """The cached vector for ``text``, embedding it on a miss."""
        key = "docqa:emb:" + _digest(self.model, self.dimension, text)
        cached = await self._store.get(key)
        if cached:
            return array.array("f", cached).tolist()
        vector = await self._inner.embed_query(text)
        await self._store.put(key, array.array("f", vector).tobytes())
        return vector


Revision = Callable[[Principal], Awaitable[str]]


class AnswerCache:
    """Finished answers, keyed so that only identical access to identical content shares one."""

    def __init__(
        self, redis: KeyValue, *, revision: Revision, model: str, ttl_s: int, lookups: Counter
    ) -> None:
        """Store answers in ``redis``; ``model`` names the LLM configuration and prompt."""
        self._store = _Store(redis, ttl_s, "answer", lookups)
        self._revision = revision
        self._model = model

    async def key_for(self, principal: Principal, question: str) -> str:
        """The entry for this asker's access, question, model and current content revision."""
        access = (principal.is_tenant_admin, principal.acl_principals())
        revision = await self._revision(principal)
        return "docqa:ans:" + _digest(
            principal.tenant_id, access, question.casefold(), self._model, revision
        )

    async def get(self, key: str) -> Answer | None:
        """The cached answer, or None."""
        cached = await self._store.get(key)
        return _decode(cached) if cached else None

    async def put(self, key: str, answer: Answer) -> None:
        """Cache ``answer`` without its usage: a hit costs no model tokens."""
        await self._store.put(key, _encode(answer))


def _encode(answer: Answer) -> bytes:
    body = asdict(answer)
    body.pop("usage")
    return json.dumps(body, default=str).encode()


def _decode(raw: bytes) -> Answer:
    body = json.loads(raw)
    citations = tuple(
        Citation(
            **{
                **c,
                "chunk_id": UUID(c["chunk_id"]),
                "document_id": UUID(c["document_id"]),
                "document_version_id": UUID(c["document_version_id"]),
            }
        )
        for c in body.pop("citations")
    )
    return Answer(**body, citations=citations)
