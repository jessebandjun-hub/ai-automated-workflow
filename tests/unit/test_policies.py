from __future__ import annotations

import pytest

from packages.common.errors import PermissionDeniedError
from packages.permissions import (
    PermissionLevel,
    PlatformPolicy,
    PlatformRole,
    ProjectRole,
    ensure_action_allowed,
    ensure_platform_role,
    ensure_project_role,
    ensure_tool_level,
)


def policy(**overrides: bool) -> PlatformPolicy:
    base = {"allow_write": False, "allow_merge": False, "allow_deploy": False}
    base.update(overrides)
    return PlatformPolicy(**base)  # type: ignore[arg-type]


def test_platform_policy_blocks_write_by_default() -> None:
    with pytest.raises(PermissionDeniedError) as exc:
        ensure_action_allowed("write", {"allow_write": True}, policy())
    assert exc.value.details["layer"] == "platform_policy"


def test_project_permission_blocks_when_platform_allows() -> None:
    with pytest.raises(PermissionDeniedError) as exc:
        ensure_action_allowed("write", {"allow_write": False}, policy(allow_write=True))
    assert exc.value.details["layer"] == "project_permission"


def test_read_is_allowed_without_policy_flag() -> None:
    ensure_action_allowed("read", {"allow_read": True}, policy())


def test_deploy_requires_both_layers() -> None:
    ensure_action_allowed("deploy", {"allow_deploy": True}, policy(allow_deploy=True))
    with pytest.raises(PermissionDeniedError):
        ensure_action_allowed("deploy", {"allow_deploy": True}, policy())


def test_platform_role_check() -> None:
    ensure_platform_role(PlatformRole.PLATFORM_ADMIN, PlatformRole.PLATFORM_ADMIN)
    with pytest.raises(PermissionDeniedError):
        ensure_platform_role(PlatformRole.VIEWER, PlatformRole.PLATFORM_ADMIN)


def test_project_role_check() -> None:
    ensure_project_role({ProjectRole.DEVELOPER}, ProjectRole.APPROVER, ProjectRole.DEVELOPER)
    with pytest.raises(PermissionDeniedError):
        ensure_project_role({ProjectRole.VIEWER}, ProjectRole.APPROVER)


def test_tool_level_must_not_exceed_max() -> None:
    ensure_tool_level(PermissionLevel.READ, PermissionLevel.SANDBOX)
    with pytest.raises(PermissionDeniedError):
        ensure_tool_level(PermissionLevel.INDEPENDENT_APPROVAL, PermissionLevel.SANDBOX)
