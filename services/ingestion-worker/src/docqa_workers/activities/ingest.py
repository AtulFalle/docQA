"""Ingestion activities: all the I/O of turning an uploaded file into searchable chunks.

Steps pass object keys and small values only, never file contents (Temporal message limits,
ADR 0006 §8). The file is kept in a local cache while a version is ingested; a step that runs
on a fresh worker downloads it again. Every step is safe to run twice.

``prepare``: stream the file from quarantine while hashing it, check size, hash, real type and
page count, promote it to ``raw/`` and mark the version processing.
``index_batch``: read 50 pages, chunk, screen the chunks for prompt injection (high-risk
chunks are flagged and never retrieved), embed, upsert chunks in Postgres and points in Qdrant,
record progress.
``finalize``: drop leftovers past the last chunk, mark the version ready and current.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from docqa_core.config import IngestSettings
from docqa_core.domain.documents import Chunk, Document, Heading, ParsedPage
from docqa_core.domain.errors import (
    ConfigError,
    DocumentRejectedError,
    InvalidInputError,
    NotFoundError,
)
from docqa_core.ingestion import detect_media_type, embedding_text, open_pages
from docqa_core.logging import get_logger
from docqa_core.providers import Chunker, Embedder, InjectionClassifier
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.screening import Risk, Screening, screen_chunk, with_probability
from docqa_core.search_index import EmbedderSpec, IndexTarget
from docqa_core.telemetry import get_meter
from docqa_core.value_sets import Distance, RejectionReason
from docqa_workers.object_store import ObjectStore
from docqa_workers.versions import Extracted, VersionContext, VersionStore

log = get_logger(__name__)
_flagged_chunks = get_meter("docqa.workers").create_counter(
    "docqa.ingest.chunks.flagged",
    unit="{chunk}",
    description="Chunks rated high injection risk at ingest and excluded from retrieval.",
)

# Seconds per page batch and stage (extract, chunk, screen, embed, store): the embedder's share
# of ingest time (G1.4) and the cost of L3 screening (G6.6) on the Goal board.
_stage_duration = get_meter("docqa.workers").create_histogram(
    "docqa.ingest.stage.duration",
    unit="s",
    description="Time of one ingest stage for one page batch.",
    explicit_bucket_boundaries_advisory=(
        0.001,
        0.005,
        0.01,
        0.05,
        0.1,
        0.25,
        0.5,
        1,
        2.5,
        5,
        10,
        30,
    ),
)

REJECTED = "DocumentRejected"
"""ApplicationError type for a rejection; its first detail is the RejectionReason."""


@dataclass
class IngestInput:
    """Identifies the job and the document version an activity operates on."""

    job_id: str
    tenant_id: str
    document_id: str
    document_version_id: str


@dataclass
class IngestResult:
    """Outcome of a workflow run."""

    document_version_id: str
    stages_completed: list[str]


@dataclass
class Prepared:
    """The checked file, ready to be read in batches."""

    object_key: str
    media_type: str
    page_count: int
    batch_pages: int


@dataclass
class BatchInput:
    """One batch of pages to index, and where the previous batch left off."""

    params: IngestInput
    prepared: Prepared
    first_page: int
    last_page: int
    first_ordinal: int
    headings: list[Heading] = field(default_factory=list)


@dataclass
class BatchResult:
    """Where the next batch continues."""

    next_ordinal: int
    headings: list[Heading]


@dataclass
class FinalizeInput:
    """The finished version and how many chunks it has."""

    params: IngestInput
    chunk_count: int


@dataclass
class OutcomeInput:
    """How a version ended when it did not become ready."""

    params: IngestInput
    rejection_reason: str | None
    error_code: str
    message: str


@dataclass
class IngestDeps:
    """What the activities use, built once when the worker starts."""

    versions: VersionStore
    storage: ObjectStore
    embedder: Embedder
    chunker: Chunker
    embedder_spec: EmbedderSpec
    settings: IngestSettings
    index_for: Callable[[IndexTarget], QdrantIndex]
    resolve_index: Callable[[EmbedderSpec], Awaitable[IndexTarget]]
    classifier: InjectionClassifier | None = None


async def _translated[T](fn: Callable[[], Awaitable[T]]) -> T:
    """Turn domain errors into Temporal errors: rejections and bad input are never retried."""
    try:
        return await fn()
    except DocumentRejectedError as exc:
        raise ApplicationError(
            exc.message, exc.reason.value, type=REJECTED, non_retryable=True
        ) from exc
    except (InvalidInputError, ConfigError, NotFoundError) as exc:
        raise ApplicationError(exc.message, type=exc.code, non_retryable=True) from exc


class IngestActivities:
    """The ingest steps, bound to the worker's stores and providers."""

    def __init__(self, deps: IngestDeps) -> None:
        """Keep the dependencies; the search index is resolved on first use."""
        self._deps = deps
        self._target: IndexTarget | None = None
        self._index: QdrantIndex | None = None

    @activity.defn(name="prepare_version")
    async def prepare_version(self, params: IngestInput) -> Prepared:
        """Check the uploaded file and move it from quarantine to raw storage."""
        return await _translated(lambda: self._prepare(params))

    @activity.defn(name="index_batch")
    async def index_batch(self, batch: BatchInput) -> BatchResult:
        """Read, chunk, embed and store one batch of pages."""
        return await _translated(lambda: self._index_batch(batch))

    @activity.defn(name="finalize_version")
    async def finalize_version(self, final: FinalizeInput) -> None:
        """Mark the version ready and current."""
        await _translated(lambda: self._finalize(final))

    @activity.defn(name="record_outcome")
    async def record_outcome(self, outcome: OutcomeInput) -> None:
        """Mark the version rejected or failed, and drop its local copy."""
        ctx = await self._deps.versions.context(*_ids(outcome.params))
        if outcome.rejection_reason is not None:
            reason = RejectionReason(outcome.rejection_reason)
            await self._deps.versions.reject(ctx, reason, outcome.message)
        else:
            await self._deps.versions.fail(ctx, outcome.error_code, outcome.message)
        self._cache_path(ctx.version_id).unlink(missing_ok=True)

    async def _prepare(self, params: IngestInput) -> Prepared:
        ctx = await self._deps.versions.context(*_ids(params))
        source_key = ctx.quarantine_key or ctx.object_key
        if source_key is None:
            raise InvalidInputError("the version has no stored file")
        local = await self._deps.storage.download(source_key, self._cache_path(ctx.version_id))
        activity.heartbeat("downloaded")
        _check_file(ctx, local.size_bytes, local.sha256)
        media_type = detect_media_type(local.head, ctx.declared_mime or "")
        if media_type is None:
            raise DocumentRejectedError(
                RejectionReason.UNSUPPORTED_TYPE, "the file is not a PDF, text or Markdown file"
            )
        pages = open_pages(local.path, media_type)
        try:
            page_count = pages.page_count
        finally:
            pages.close()
        self._check_pages(ctx, page_count)
        raw_key = f"raw/{ctx.tenant_id}/{ctx.version_id}"
        if ctx.quarantine_key is not None:
            await self._deps.storage.promote(ctx.quarantine_key, raw_key)
        await self._deps.versions.start_processing(
            ctx,
            Extracted(
                content_hash=local.sha256,
                detected_mime=media_type,
                object_key=raw_key,
                page_count=page_count,
                parser="pypdf" if media_type == "application/pdf" else "text",
            ),
        )
        log.info("ingest.prepared", document_version_id=str(ctx.version_id), pages=page_count)
        return Prepared(
            object_key=raw_key,
            media_type=media_type,
            page_count=page_count,
            batch_pages=self._deps.settings.batch_pages,
        )

    async def _index_batch(self, batch: BatchInput) -> BatchResult:
        deps = self._deps
        ctx = await deps.versions.context(*_ids(batch.params))
        path = await self._local_copy(ctx, batch.prepared.object_key)
        stage = _StageClock()
        source = open_pages(path, batch.prepared.media_type)
        try:
            pages = source.read(batch.first_page, batch.last_page)
        finally:
            source.close()
        stage.done("extract")
        document = Document(
            id=ctx.document_id,
            tenant_id=ctx.tenant_id,
            version_id=ctx.version_id,
            title=ctx.title,
            acl_principals=ctx.acl_principals,
        )
        chunked = deps.chunker.chunk_pages(
            document, pages, first_ordinal=batch.first_ordinal, headings=tuple(batch.headings)
        )
        self._check_chunks(ctx, chunked.next_ordinal)
        stage.done("chunk")
        chunks = (
            await _screened(chunked.chunks, pages, deps.classifier)
            if deps.settings.screen_chunks
            else chunked.chunks
        )
        stage.done("screen")
        vectors = await deps.embedder.embed_documents([embedding_text(c) for c in chunks])
        stage.done("embed")
        activity.heartbeat(batch.last_page)
        await deps.versions.save_chunks(ctx, chunks, deps.chunker.version)
        await (await self._qdrant()).upsert(chunks, vectors)
        stage.done("store")
        log.info(
            "ingest.batch_indexed",
            document_id=str(ctx.document_id),
            first_page=batch.first_page,
            last_page=batch.last_page,
        )
        await deps.versions.progress(
            ctx,
            uuid.UUID(batch.params.job_id),
            step="index",
            current=batch.last_page,
            total=batch.prepared.page_count,
        )
        return BatchResult(next_ordinal=chunked.next_ordinal, headings=list(chunked.headings))

    async def _finalize(self, final: FinalizeInput) -> None:
        ctx = await self._deps.versions.context(*_ids(final.params))
        index = await self._qdrant()
        await index.delete_version(
            tenant_id=ctx.tenant_id,
            document_version_id=ctx.version_id,
            from_ordinal=final.chunk_count,
        )
        target = self._target
        if target is None:  # set by _qdrant(); keeps mypy and the reader certain
            raise ConfigError("search index not resolved")
        await self._deps.versions.finish(
            ctx, chunk_count=final.chunk_count, index_id=target.index_id
        )
        self._cache_path(ctx.version_id).unlink(missing_ok=True)
        log.info("ingest.ready", document_version_id=str(ctx.version_id), chunks=final.chunk_count)

    async def _qdrant(self) -> QdrantIndex:
        if self._index is None:
            target = await self._deps.resolve_index(self._deps.embedder_spec)
            index = self._deps.index_for(target)
            await index.ensure_collection(dimension=target.dimension, distance=Distance.COSINE)
            self._target, self._index = target, index
        return self._index

    async def _local_copy(self, ctx: VersionContext, object_key: str) -> Path:
        path = self._cache_path(ctx.version_id)
        if not path.exists():
            await self._deps.storage.download(object_key, path)
        return path

    def _cache_path(self, version_id: uuid.UUID) -> Path:
        return self._deps.settings.cache_dir / str(version_id)

    def _check_pages(self, ctx: VersionContext, page_count: int) -> None:
        limit = min(ctx.max_pages or self._deps.settings.max_pages, self._deps.settings.max_pages)
        if page_count > limit:
            raise DocumentRejectedError(
                RejectionReason.TOO_MANY_PAGES, f"{page_count} pages; the limit is {limit}"
            )
        if page_count == 0:
            raise DocumentRejectedError(RejectionReason.UNSUPPORTED_TYPE, "the file has no pages")

    def _check_chunks(self, ctx: VersionContext, chunk_count: int) -> None:
        settings = self._deps.settings
        limit = min(ctx.max_chunks or settings.max_chunks, settings.max_chunks)
        if chunk_count > limit:
            raise DocumentRejectedError(
                RejectionReason.TOO_MANY_CHUNKS, f"more than {limit} chunks"
            )

    async def aclose(self) -> None:
        """Close the Qdrant client if one was opened."""
        if self._index is not None:
            with contextlib.suppress(Exception):  # shutting down; nothing useful to do on error
                await self._index.aclose()


def _check_file(ctx: VersionContext, size_bytes: int, sha256: str) -> None:
    if size_bytes != ctx.size_bytes:
        raise DocumentRejectedError(
            RejectionReason.HASH_MISMATCH,
            f"stored {size_bytes} bytes but {ctx.size_bytes} were uploaded",
        )
    if ctx.declared_sha256 is not None and sha256 != ctx.declared_sha256:
        raise DocumentRejectedError(
            RejectionReason.HASH_MISMATCH, "the file's SHA-256 differs from the declared one"
        )


class _StageClock:
    """Records the time since the previous stage ended into ``docqa.ingest.stage.duration``."""

    def __init__(self) -> None:
        self._last = time.perf_counter()

    def done(self, stage: str) -> None:
        now = time.perf_counter()
        _stage_duration.record(now - self._last, {"stage": stage})
        self._last = now


async def _screened(
    chunks: Sequence[Chunk], pages: Sequence[ParsedPage], classifier: InjectionClassifier | None
) -> tuple[Chunk, ...]:
    """The chunks, with those rated high injection risk flagged (L3); logs rule ids, no text.

    The classifier runs, in one batch off the event loop, only on chunks a rule matched but did
    not already rate high.
    """
    hidden = {page.number for page in pages if page.hidden_text}
    screenings = [_screening(chunk, hidden) for chunk in chunks]
    suspicious = [i for i, s in enumerate(screenings) if s.score > 0 and s.risk is not Risk.HIGH]
    if classifier is not None and suspicious:
        texts = [chunks[i].text for i in suspicious]
        probabilities = await asyncio.to_thread(classifier.score, texts)
        for i, probability in zip(suspicious, probabilities, strict=True):
            screenings[i] = with_probability(screenings[i], probability)
    return tuple(_flag(chunk, s) for chunk, s in zip(chunks, screenings, strict=True))


def _screening(chunk: Chunk, hidden_pages: set[int]) -> Screening:
    first = chunk.page_start or 0  # pages are numbered from 1, so 0 is never hidden
    invisible = not hidden_pages.isdisjoint(range(first, (chunk.page_end or first) + 1))
    return screen_chunk(chunk.text, invisible=invisible)


def _flag(chunk: Chunk, screening: Screening) -> Chunk:
    if screening.risk is not Risk.HIGH:
        return chunk
    log.warning("ingest.chunk_flagged", ordinal=chunk.ordinal, rules=list(screening.rules))
    _flagged_chunks.add(1)
    return replace(chunk, flagged=True)


def _ids(params: IngestInput) -> tuple[uuid.UUID, uuid.UUID]:
    return uuid.UUID(params.tenant_id), uuid.UUID(params.document_version_id)
