"""Permission sync activity: copies a document's current grants onto its Qdrant points."""

import uuid
from dataclasses import dataclass, field

from docqa_core.search_index import IndexTarget
from docqa_workers.activities.permissions import PermissionActivities, PermissionDeps, SyncInput
from docqa_workers.permissions import GrantSnapshot

TENANT = uuid.uuid4()
DOC = uuid.uuid4()
INPUT = SyncInput(job_id="j1", tenant_id=str(TENANT), document_id=str(DOC))
TARGET = IndexTarget(index_id=uuid.uuid4(), collection="chunks_fake", dimension=64)


@dataclass
class FakeStore:
    snapshot_value: GrantSnapshot | None
    synced: list[int] = field(default_factory=list)

    async def snapshot(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> GrantSnapshot | None:
        assert (tenant_id, document_id) == (TENANT, DOC)
        return self.snapshot_value

    async def mark_synced(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, revision: int
    ) -> None:
        self.synced.append(revision)


@dataclass
class FakeIndex:
    writes: list[tuple[str, ...]] = field(default_factory=list)

    async def set_document_principals(
        self, *, tenant_id: uuid.UUID, document_id: uuid.UUID, principals: tuple[str, ...]
    ) -> None:
        assert (tenant_id, document_id) == (TENANT, DOC)
        self.writes.append(principals)


def activities(store: FakeStore, index: FakeIndex, target: IndexTarget | None = TARGET):
    async def active() -> IndexTarget | None:
        return target

    deps = PermissionDeps(
        store=store,  # type: ignore[arg-type]  # structural fake
        active_index=active,
        index_for=lambda _target: index,  # type: ignore[arg-type,return-value]  # fake
    )
    return PermissionActivities(deps)


async def test_sync_writes_the_current_principals_and_records_the_revision() -> None:
    store = FakeStore(GrantSnapshot(revision=4, principals=("g:hr", "t")))
    index = FakeIndex()

    result = await activities(store, index).sync_permissions(INPUT)

    assert result.revision == 4
    assert index.writes == [("g:hr", "t")]
    assert store.synced == [4]


async def test_sync_records_the_revision_when_nothing_is_indexed_yet() -> None:
    store = FakeStore(GrantSnapshot(revision=2, principals=("t",)))
    index = FakeIndex()

    await activities(store, index, target=None).sync_permissions(INPUT)

    assert index.writes == []
    assert store.synced == [2]


async def test_sync_does_nothing_for_a_deleted_document() -> None:
    store = FakeStore(None)
    index = FakeIndex()

    result = await activities(store, index).sync_permissions(INPUT)

    assert result.revision is None
    assert index.writes == []
    assert store.synced == []
