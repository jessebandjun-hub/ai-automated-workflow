"""角色与权限级别定义。"""

from __future__ import annotations

from enum import StrEnum


class PlatformRole(StrEnum):
    PLATFORM_ADMIN = "platform_admin"
    DEVELOPER = "developer"
    VIEWER = "viewer"


class ProjectRole(StrEnum):
    MAINTAINER = "maintainer"
    APPROVER = "approver"
    DEVELOPER = "developer"
    VIEWER = "viewer"


class PermissionLevel(StrEnum):
    """工具权限级别，与 docs/02 第 4.1 节一致。"""

    READ = "read"
    CONTROLLED_WRITE = "controlled_write"
    SANDBOX = "sandbox"
    AUTHORIZED = "authorized"
    INDEPENDENT_APPROVAL = "independent_approval"
