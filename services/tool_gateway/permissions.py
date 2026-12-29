"""Agent 工具白名单与项目权限校验（docs/02 第 1.1 节，docs/04 第 5.2 节）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from packages.common.errors import InvalidArgumentError, PermissionDeniedError
from packages.permissions import PlatformPolicy, ensure_action_allowed, ensure_tool_level
from packages.permissions.roles import PermissionLevel
from services.project.service import CONFIG_STATUS_ACTIVE, PROJECT_STATUS_ACTIVE, ProjectInfo
from services.tool_gateway.errors import PERMISSION_DENIED, TOOL_NOT_ALLOWED, ToolError

_SIZE_UNITS: dict[str, int] = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}


@dataclass(frozen=True)
class AgentConfig:
    """configs/agents/*.yaml 的运行时表示。"""

    agent: str
    tools: frozenset[str]
    max_tool_calls_per_run: int | None = None
    max_result_bytes_total: int | None = None
    model_tier: str | None = None


class _LimitsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tool_calls_per_run: int | None = Field(default=None, ge=1)
    max_result_bytes_total: str | int | None = None


class _AgentFileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1, max_length=64)
    tools: list[str] = Field(default_factory=list)
    limits: _LimitsModel = Field(default_factory=_LimitsModel)
    model_tier: str | None = None


def _parse_size(value: str | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = value.strip().upper().replace(" ", "")
    for unit in sorted(_SIZE_UNITS, key=len, reverse=True):
        if text.endswith(unit):
            return int(float(text[: -len(unit)]) * _SIZE_UNITS[unit])
    return int(text)


def load_agent_configs(directory: Path) -> dict[str, AgentConfig]:
    """加载目录下全部 Agent 配置；文件名必须与 agent 字段一致。"""
    configs: dict[str, AgentConfig] = {}
    for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
        try:
            raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise InvalidArgumentError(
                "Agent 配置不是合法的 YAML", details={"file": path.name, "reason": str(exc)}
            ) from exc
        if not isinstance(raw, dict):
            raise InvalidArgumentError("Agent 配置顶层必须是映射", details={"file": path.name})

        try:
            parsed = _AgentFileModel.model_validate(raw)
        except ValidationError as exc:
            raise InvalidArgumentError(
                "Agent 配置校验失败",
                details={"file": path.name, "errors": exc.errors(include_url=False)},
            ) from exc

        if parsed.agent != path.stem:
            raise InvalidArgumentError(
                "Agent 配置的 agent 字段必须与文件名一致",
                details={"file": path.name, "agent": parsed.agent},
            )
        if parsed.agent in configs:
            raise InvalidArgumentError("Agent 配置重复", details={"agent": parsed.agent})

        try:
            max_bytes = _parse_size(parsed.limits.max_result_bytes_total)
        except ValueError as exc:
            raise InvalidArgumentError(
                "limits.max_result_bytes_total 无法解析",
                details={"file": path.name, "value": parsed.limits.max_result_bytes_total},
            ) from exc

        configs[parsed.agent] = AgentConfig(
            agent=parsed.agent,
            tools=frozenset(parsed.tools),
            max_tool_calls_per_run=parsed.limits.max_tool_calls_per_run,
            max_result_bytes_total=max_bytes,
            model_tier=parsed.model_tier,
        )
    return configs


def ensure_agent_tool(configs: Mapping[str, AgentConfig], *, agent: str, tool: str) -> AgentConfig:
    """Agent 工具白名单校验：Prompt 自述不能获得额外工具。"""
    config = configs.get(agent)
    if config is None:
        raise ToolError(TOOL_NOT_ALLOWED, "未知的 Agent", details={"agent": agent})
    if tool not in config.tools:
        raise ToolError(
            TOOL_NOT_ALLOWED,
            "工具不在该 Agent 白名单内",
            details={"agent": agent, "tool": tool, "allowed": sorted(config.tools)},
        )
    return config


def ensure_project_readable(project: ProjectInfo, policy: PlatformPolicy) -> None:
    """项目权限校验：项目已审核生效，且平台策略 ∩ 项目权限允许读。"""
    if project.status != PROJECT_STATUS_ACTIVE or project.config_status != CONFIG_STATUS_ACTIVE:
        raise ToolError(
            PERMISSION_DENIED,
            "项目未生效或已停用",
            details={
                "project_id": project.project_key,
                "status": project.status,
                "config_status": project.config_status,
            },
        )
    try:
        ensure_action_allowed("read", project.permissions, policy)
    except PermissionDeniedError as exc:
        raise ToolError(PERMISSION_DENIED, exc.message, details=exc.details) from exc


def ensure_tool_level_allowed(level: PermissionLevel) -> None:
    """一期只开放只读工具：注册表出现更高权限级别的工具即拒绝。"""
    try:
        ensure_tool_level(level, PermissionLevel.READ)
    except PermissionDeniedError as exc:
        raise ToolError(PERMISSION_DENIED, exc.message, details=exc.details) from exc
