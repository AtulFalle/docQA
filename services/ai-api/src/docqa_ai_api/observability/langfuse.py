"""Send LLM traces to Langfuse through its public ingestion API.

Events are queued in memory and posted in batches by one background task, so an answer never
waits for Langfuse and never fails because of it. A full queue drops its oldest event; a failed
post is logged and its batch dropped. Both are counted in ``docqa_langfuse_events_dropped_total``.

The API is ``POST /api/public/ingestion`` with the project's public and secret key as basic
auth. It answers 207 with per-event errors, which are logged.
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import httpx
from opentelemetry.metrics import Counter

from docqa_core.config import LangfuseSettings
from docqa_core.logging import get_logger
from docqa_core.telemetry import get_meter

INGESTION_PATH = "/api/public/ingestion"
HTTP_MULTI_STATUS = 207

log = get_logger(__name__)

type Event = dict[str, Any]


class EventSink(Protocol):
    """Where trace events go. ``emit`` never blocks and never raises."""

    def emit(self, events: list[Event]) -> None:
        """Queue ``events`` to be sent."""

    async def aclose(self) -> None:
        """Send what is queued and stop."""


class NoopSink:
    """Used when Langfuse is disabled."""

    def emit(self, events: list[Event]) -> None:
        """Drop ``events``."""

    async def aclose(self) -> None:
        """Nothing to close."""


def event(kind: str, body: Mapping[str, Any]) -> Event:
    """Wrap ``body`` as one ingestion event of ``kind`` (``trace-create``, ``span-create``...)."""
    return {
        "id": str(uuid4()),
        "type": kind,
        "timestamp": datetime.now(UTC).isoformat(),
        "body": dict(body),
    }


class LangfuseSink:
    """Batches events and posts them to Langfuse from a background task."""

    def __init__(
        self,
        settings: LangfuseSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        dropped: Counter | None = None,
    ) -> None:
        """Configure the sink. The HTTP client and task start on the first ``emit``."""
        self._settings = settings
        self._transport = transport
        self._queue: deque[Event] = deque()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._client: httpx.AsyncClient | None = None
        self._closed = False
        self._dropped = dropped if dropped is not None else _dropped_counter()

    @property
    def pending(self) -> int:
        """Events queued but not sent yet."""
        return len(self._queue)

    def emit(self, events: list[Event]) -> None:
        """Queue ``events``; drop the oldest when the queue is full."""
        if self._closed:
            self._dropped.add(len(events), {"reason": "closed"})
            return
        self._queue.extend(events)
        overflow = len(self._queue) - self._settings.max_queue
        if overflow > 0:
            for _ in range(overflow):
                self._queue.popleft()
            self._dropped.add(overflow, {"reason": "queue_full"})
        self._start()
        if len(self._queue) >= self._settings.batch_size:
            self._wake.set()

    async def flush(self) -> None:
        """Send everything queued now, in batches."""
        while self._queue:
            batch = [
                self._queue.popleft()
                for _ in range(min(self._settings.batch_size, len(self._queue)))
            ]
            await self._post(batch)

    async def aclose(self) -> None:
        """Stop the background task, send what is left and close the HTTP client."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):  # cancelled on purpose
                await self._task
        await self.flush()
        if self._client is not None:
            await self._client.aclose()

    def _start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        while True:
            with contextlib.suppress(TimeoutError):  # the interval elapsed: flush anyway
                await asyncio.wait_for(self._wake.wait(), self._settings.flush_interval_s)
            self._wake.clear()
            await self.flush()

    async def _post(self, batch: list[Event]) -> None:
        try:
            response = await self._http().post(INGESTION_PATH, json={"batch": batch})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            self._dropped.add(len(batch), {"reason": "post_failed"})
            log.warning("langfuse.batch.failed", count=len(batch), error=type(exc).__name__)
            return
        if response.status_code == HTTP_MULTI_STATUS:
            errors = response.json().get("errors") or []
            if errors:
                self._dropped.add(len(errors), {"reason": "rejected"})
                log.warning(
                    "langfuse.batch.rejected", count=len(errors), status=errors[0].get("status")
                )

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._settings.host,
                auth=(self._settings.public_key, self._settings.secret_key.get_secret_value()),
                timeout=self._settings.timeout_s,
                transport=self._transport,
            )
        return self._client


def _dropped_counter() -> Counter:
    return get_meter("docqa.ai_api").create_counter(
        "docqa.langfuse.events.dropped",
        unit="{event}",
        description="Langfuse events dropped because the queue was full or a post failed.",
    )


def build_sink(settings: LangfuseSettings) -> EventSink:
    """Return a Langfuse sink when enabled, otherwise one that drops everything."""
    return LangfuseSink(settings) if settings.enabled else NoopSink()
