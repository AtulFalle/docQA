"""Permission sync: copy a document's current grants onto its vectors in Qdrant.

Search filters vectors by ``acl_principals`` before ranking (ADR 0006), so a grant change only
reaches vector search once the points carry the new principal set. Revocations are safe before
that (ai-api re-checks Postgres grants when it loads hits); new grants are found by keyword
search until then. The sync is idempotent: it always writes the current set, so a retried or
repeated job converges.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from temporalio import activity

from docqa_core.logging import get_logger
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.search_index import IndexTarget
from docqa_workers.permissions import PermissionStore

log = get_logger(__name__)


@dataclass
class SyncInput:
    """Which document to sync, and the job that asked for it."""

    job_id: str
    tenant_id: str
    document_id: str


@dataclass
class SyncResult:
    """The ACL revision the vectors now carry; None when the document is gone."""

    revision: int | None


@dataclass(frozen=True, slots=True)
class PermissionDeps:
    """What the sync needs: grants in Postgres, and the active Qdrant index."""

    store: PermissionStore
    active_index: Callable[[], Awaitable[IndexTarget | None]]
    index_for: Callable[[IndexTarget], QdrantIndex]


class PermissionActivities:
    """The permission sync step, bound to its dependencies when the worker starts."""

    def __init__(self, deps: PermissionDeps) -> None:
        """Use ``deps`` for every sync."""
        self._deps = deps

    @activity.defn(name="sync_permissions")
    async def sync_permissions(self, params: SyncInput) -> SyncResult:
        """Write the document's current principal set onto all its points."""
        tenant_id = uuid.UUID(params.tenant_id)
        document_id = uuid.UUID(params.document_id)
        snapshot = await self._deps.store.snapshot(tenant_id, document_id)
        if snapshot is None:  # deleted meanwhile: its points go with the delete workflow
            return SyncResult(revision=None)
        target = await self._deps.active_index()
        if target is not None:  # no index yet means nothing is embedded yet
            await self._deps.index_for(target).set_document_principals(
                tenant_id=tenant_id,
                document_id=document_id,
                principals=snapshot.principals,
            )
        await self._deps.store.mark_synced(tenant_id, document_id, snapshot.revision)
        log.info(
            "permissions.synced",
            job_id=params.job_id,
            document_id=params.document_id,
            revision=snapshot.revision,
            principals=len(snapshot.principals),
        )
        return SyncResult(revision=snapshot.revision)
