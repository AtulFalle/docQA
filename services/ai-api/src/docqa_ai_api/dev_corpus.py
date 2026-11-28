"""Load a local Markdown corpus into the in-memory stack (env=local only).

The corpus layout is the eval one (``eval/README.md``): ``<doc_id>.md`` files with
``<!-- page: N -->`` markers, and ``manifest.json`` mapping each ``doc_id`` to
``{tenant_id, acl_groups, title}``. Names in the manifest become UUIDs with ``uuid5``, so every
caller (tests, the PR-109 database seed, a curl in the README) derives the same ids:

- tenant ``tenant_demo`` -> ``dev_tenant_id("tenant_demo")``
- group ``hr`` -> ``dev_group_id("tenant_demo", "hr")``; the group ``all`` means the whole tenant
- document ``policy_leave`` -> ``dev_document_id("tenant_demo", "policy_leave")``
"""

import json
import uuid
from dataclasses import dataclass
from pathlib import Path

from docqa_ai_api.services.indexing import Indexer
from docqa_core.domain.access import TENANT_PRINCIPAL, group_principal
from docqa_core.domain.documents import Document
from docqa_core.domain.errors import ConfigError

DEV_NAMESPACE = uuid.UUID("4b0c2a0e-6c1a-5f8e-8d3b-2f6a1e9c7d40")
ALL_GROUP = "all"
MEDIA_TYPE = "text/markdown"

# The eval seed users (eval/src/docqa_eval/dataset.py, SEED_USER_GROUPS) and the groups they
# belong to. "all" is implicit: everyone in the tenant can read tenant-wide documents.
DEV_USERS: dict[str, tuple[str, ...]] = {
    "u_hr_1": ("hr",),
    "u_legal_1": ("legal",),
    "u_eng_1": (),
}


def dev_tenant_id(tenant: str) -> uuid.UUID:
    """Return the stable id of a corpus tenant name."""
    return uuid.uuid5(DEV_NAMESPACE, f"tenant:{tenant}")


def dev_group_id(tenant: str, group: str) -> uuid.UUID:
    """Return the stable id of a group name within a tenant."""
    return uuid.uuid5(DEV_NAMESPACE, f"group:{tenant}:{group}")


def dev_user_id(tenant: str, user: str) -> uuid.UUID:
    """Return the stable id of a user name within a tenant."""
    return uuid.uuid5(DEV_NAMESPACE, f"user:{tenant}:{user}")


def dev_document_id(tenant: str, doc_id: str) -> uuid.UUID:
    """Return the stable id of a corpus document."""
    return uuid.uuid5(DEV_NAMESPACE, f"document:{tenant}:{doc_id}")


@dataclass(frozen=True, slots=True)
class CorpusEntry:
    """One manifest entry, resolved to ids."""

    doc_id: str
    tenant: str
    groups: tuple[str, ...]
    path: Path
    document: Document


def read_manifest(directory: Path) -> list[CorpusEntry]:
    """Resolve ``manifest.json`` in ``directory`` to documents with ids and ACL principals.

    Raises:
        ConfigError: If the manifest or a listed file is missing, or an entry is malformed.
    """
    manifest = directory / "manifest.json"
    try:
        raw: object = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"dev corpus manifest {manifest} could not be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"dev corpus manifest {manifest} must be a JSON object")
    return [_entry(directory, str(doc_id), meta) for doc_id, meta in sorted(raw.items())]


async def load_dev_corpus(indexer: Indexer, directory: Path) -> int:
    """Index every document in the corpus and return the number of chunks stored."""
    total = 0
    for entry in read_manifest(directory):
        content = entry.path.read_bytes()
        total += await indexer.index(entry.document, content, media_type=MEDIA_TYPE)
    return total


def _entry(directory: Path, doc_id: str, meta: object) -> CorpusEntry:
    if not isinstance(meta, dict):
        raise ConfigError(f"dev corpus entry {doc_id!r} must be an object")
    tenant = meta.get("tenant_id")
    groups = meta.get("acl_groups")
    title = meta.get("title", doc_id)
    if not isinstance(tenant, str) or not isinstance(groups, list) or not isinstance(title, str):
        raise ConfigError(f"dev corpus entry {doc_id!r} needs tenant_id, acl_groups and title")
    path = directory / f"{doc_id}.md"
    if not path.is_file():
        raise ConfigError(f"dev corpus file {path} is missing")
    principals = tuple(
        TENANT_PRINCIPAL if group == ALL_GROUP else group_principal(dev_group_id(tenant, group))
        for group in sorted({str(group) for group in groups})
    )
    document = Document(
        id=dev_document_id(tenant, doc_id),
        tenant_id=dev_tenant_id(tenant),
        version_id=uuid.uuid5(DEV_NAMESPACE, f"version:{tenant}:{doc_id}:1"),
        title=title,
        acl_principals=principals,
    )
    return CorpusEntry(
        doc_id=doc_id,
        tenant=tenant,
        groups=tuple(sorted({str(group) for group in groups})),
        path=path,
        document=document,
    )
