"""Principal from dev headers, and the fail-closed default."""

from uuid import uuid4

import pytest

from docqa_ai_api.errors import status_for
from docqa_ai_api.security import (
    GROUPS_HEADER,
    MAX_GROUPS,
    ROLE_HEADER,
    TENANT_HEADER,
    USER_HEADER,
    principal_from_headers,
)
from docqa_core.domain import (
    ConfigError,
    InvalidInputError,
    ProviderError,
    RateLimitedError,
    UnauthenticatedError,
    UnsupportedMediaTypeError,
)
from docqa_core.value_sets import UserRole

TENANT, USER, GROUP = uuid4(), uuid4(), uuid4()
VALID = {TENANT_HEADER: str(TENANT), USER_HEADER: str(USER)}


def test_dev_headers_build_the_principal() -> None:
    headers = {**VALID, GROUPS_HEADER: f" {GROUP} ,", ROLE_HEADER: "admin"}

    principal = principal_from_headers(headers, mode="dev_headers")

    assert principal.tenant_id == TENANT
    assert principal.user_id == USER
    assert principal.group_ids == frozenset({GROUP})
    assert principal.role is UserRole.ADMIN


def test_dev_headers_default_to_a_member_without_groups() -> None:
    principal = principal_from_headers(VALID, mode="dev_headers")

    assert principal.group_ids == frozenset()
    assert principal.role is UserRole.MEMBER


def test_any_mode_other_than_dev_headers_fails_closed() -> None:
    with pytest.raises(UnauthenticatedError, match="not configured"):
        principal_from_headers(VALID, mode="signed_token")


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({USER_HEADER: str(USER)}, "X-Docqa-Tenant-Id header is required"),
        ({**VALID, USER_HEADER: "not-a-uuid"}, "X-Docqa-User-Id must be a UUID"),
        ({**VALID, GROUPS_HEADER: "g1"}, "X-Docqa-Group-Ids must be a UUID"),
        ({**VALID, ROLE_HEADER: "owner"}, "must be member or admin"),
        (
            {**VALID, GROUPS_HEADER: ",".join(str(uuid4()) for _ in range(MAX_GROUPS + 1))},
            "more than",
        ),
    ],
)
def test_bad_headers_are_unauthenticated(headers: dict[str, str], message: str) -> None:
    with pytest.raises(UnauthenticatedError, match=message):
        principal_from_headers(headers, mode="dev_headers")


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (UnsupportedMediaTypeError("x"), 415),
        (InvalidInputError("x"), 400),
        (UnauthenticatedError("x"), 401),
        (RateLimitedError("x"), 429),
        (ProviderError("x"), 502),
        (ConfigError("x"), 500),
    ],
)
def test_status_uses_the_closest_mapped_error_class(error: Exception, status: int) -> None:
    assert status_for(error) == status  # type: ignore[arg-type]
