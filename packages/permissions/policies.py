"""权限判定：平台策略 ∩ 项目权限 ∩ 角色。任一层拒绝即拒绝。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from packages.common.config import Settings
from packages.common.errors import PermissionDeniedError
from packages.permissions.roles import PermissionLevel, PlatformRole, ProjectRole

Action = Literal["read", "write", "merge", "deploy"]

_PROJECT_FLAG: dict[Action, str] = {
    "read": "allow_read",
    "write": "allow_write",
    "merge": "allow_merge",
    "deploy": "allow_deploy",
}

# 平台策略只对高风险动作设全局开关；读操作不受策略限制
_POLICY_FLAG: dict[Action, str | None] = {
    "read": None,
    "write": "allow_write",
    "merge": "allow_merge",
    "deploy": "allow_deploy",
}


@dataclass(frozen=True)
class PlatformPolicy:
    allow_write: bool
    allow_merge: bool
    allow_deploy: bool

    @classmethod
    def from_settings(cls, settings: Settings) -> PlatformPolicy:
        return cls(
            allow_write=settings.policy_allow_write,
            allow_merge=settings.policy_allow_merge,
            allow_deploy=settings.policy_allow_deploy,
        )

    def allows(self, action: Action) -> bool:
        flag = _POLICY_FLAG[action]
        if flag is None:
            return True
        return bool(getattr(self, flag))


def ensure_action_allowed(
    action: Action,
    project_permissions: dict[str, Any],
    policy: PlatformPolicy,
) -> None:
    """校验平台策略与项目权限，任一不满足即拒绝。"""
    if not policy.allows(action):
        raise PermissionDeniedError(
            f"平台策略已关闭 {action} 操作",
            details={"action": action, "layer": "platform_policy"},
        )

    flag = _PROJECT_FLAG[action]
    if not bool(project_permissions.get(flag, False)):
        raise PermissionDeniedError(
            f"项目未授权 {action} 操作",
            details={"action": action, "layer": "project_permission", "flag": flag},
        )


def ensure_platform_role(actual: PlatformRole, *allowed: PlatformRole) -> None:
    if actual not in allowed:
        raise PermissionDeniedError(
            "平台角色不足以执行该操作",
            details={"required": [str(role) for role in allowed], "actual": str(actual)},
        )


def ensure_project_role(actual: set[ProjectRole], *allowed: ProjectRole) -> None:
    if not actual.intersection(allowed):
        raise PermissionDeniedError(
            "项目角色不足以执行该操作",
            details={
                "required": [str(role) for role in allowed],
                "actual": sorted(map(str, actual)),
            },
        )


def ensure_tool_level(level: PermissionLevel, max_allowed: PermissionLevel) -> None:
    """工具权限级别不得高于当前上下文允许的上限。"""
    order = list(PermissionLevel)
    if order.index(level) > order.index(max_allowed):
        raise PermissionDeniedError(
            "工具权限级别超出当前允许范围",
            details={"tool_level": str(level), "max_allowed": str(max_allowed)},
        )
