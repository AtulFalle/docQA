"""Who is asking: the principal the backend vouches for.

ai-api is internal (ADR 0005); the NestJS backend authenticates the user and passes the
principal on. Two modes, chosen by ``settings.internal_auth``:

- ``signed_token`` (default): a signed internal token. It arrives in PR-804; until then every
  query is rejected with 401, so a misconfigured deployment fails closed.
- ``dev_headers`` (``env=local`` only, enforced by ``Settings``): plain headers
  ``X-Docqa-Tenant-Id``, ``X-Docqa-User-Id``, ``X-Docqa-Group-Ids`` (comma-separated) and
  ``X-Docqa-Role`` (``member`` or ``admin``).
"""

from collections.abc import Mapping
from uuid import UUID

from fastapi import Request

from docqa_core.domain.access import Principal
from docqa_core.domain.errors import UnauthenticatedError
from docqa_core.value_sets import UserRole

TENANT_HEADER = "X-Docqa-Tenant-Id"
USER_HEADER = "X-Docqa-User-Id"
GROUPS_HEADER = "X-Docqa-Group-Ids"
ROLE_HEADER = "X-Docqa-Role"
MAX_GROUPS = 500


def principal_from_headers(headers: Mapping[str, str], *, mode: str) -> Principal:
    """Build the principal from request headers in ``dev_headers`` mode.

    Raises:
        UnauthenticatedError: In any other mode, or if a header is missing or malformed.
    """
    if mode != "dev_headers":
        raise UnauthenticatedError("internal authentication is not configured for this request")
    tenant_id = _uuid(headers.get(TENANT_HEADER), TENANT_HEADER)
    user_id = _uuid(headers.get(USER_HEADER), USER_HEADER)
    raw_groups = [g.strip() for g in headers.get(GROUPS_HEADER, "").split(",") if g.strip()]
    if len(raw_groups) > MAX_GROUPS:
        raise UnauthenticatedError(f"{GROUPS_HEADER} lists more than {MAX_GROUPS} groups")
    groups = frozenset(_uuid(group, GROUPS_HEADER) for group in raw_groups)
    try:
        role = UserRole(headers.get(ROLE_HEADER, UserRole.MEMBER.value))
    except ValueError:
        raise UnauthenticatedError(f"{ROLE_HEADER} must be member or admin") from None
    return Principal(tenant_id=tenant_id, user_id=user_id, group_ids=groups, role=role)


async def get_principal(request: Request) -> Principal:
    """FastAPI dependency: the principal of the current request."""
    mode: str = request.app.state.settings.internal_auth
    return principal_from_headers(request.headers, mode=mode)


def _uuid(value: str | None, header: str) -> UUID:
    if not value:
        raise UnauthenticatedError(f"{header} header is required")
    try:
        return UUID(value)
    except ValueError:
        raise UnauthenticatedError(f"{header} must be a UUID") from None
