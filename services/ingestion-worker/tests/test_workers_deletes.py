"""Delete activity: removes a deleted document's points, unless it was restored meanwhile."""

import uuid
from dataclasses import dataclass, field

from docqa_core.search_index import IndexTarget
from docqa_workers.activities.deletes import DeleteActivities, DeleteDeps, DeleteInput

TENANT = uuid.uuid4()
DOC = uuid.uuid4()
INPUT = DeleteInput(job_id="j1", tenant_id=str(TENANT), document_id=str(DOC))
TARGET = IndexTarget(index_id=uuid.uuid4(), collection="chunks_fake", dimension=64)


@dataclass
class FakeIndex:
    deleted: list[uuid.UUID] = field(default_factory=list)

    async def delete_document(self, *, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        assert tenant_id == TENANT
        self.deleted.append(document_id)


def activities(*, deleted: bool, index: FakeIndex, target: IndexTarget | None = TARGET):
    async def is_deleted(tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool:
        return deleted

    async def active() -> IndexTarget | None:
        return target

    return DeleteActivities(
        DeleteDeps(
            is_deleted=is_deleted,
            active_index=active,
            index_for=lambda _t: index,  # type: ignore[arg-type,return-value]  # fake
        )
    )


async def test_removes_the_points_of_a_deleted_document() -> None:
    index = FakeIndex()
    result = await activities(deleted=True, index=index).delete_document_vectors(INPUT)
    assert result.removed is True
    assert index.deleted == [DOC]


async def test_leaves_a_restored_document_alone() -> None:
    index = FakeIndex()
    result = await activities(deleted=False, index=index).delete_document_vectors(INPUT)
    assert result.removed is False
    assert index.deleted == []


async def test_succeeds_when_nothing_was_ever_indexed() -> None:
    index = FakeIndex()
    result = await activities(deleted=True, index=index, target=None).delete_document_vectors(INPUT)
    assert result.removed is True
    assert index.deleted == []
