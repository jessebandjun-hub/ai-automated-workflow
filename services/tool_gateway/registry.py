"""工具注册表、调用协议与工具上下文（docs/02 第 4 节，docs/04 第 5.2 节）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from packages.permissions.roles import PermissionLevel
from services.context.git_provider import GitProvider
from services.context.retriever import HybridRetriever
from services.context.snapshot import ContextSnapshot
from services.context.store import ContextStore
from services.project.ignore_rules import PathRules
from services.project.service import ProjectDirectory, ProjectInfo
from services.tool_gateway.errors import SNAPSHOT_MISMATCH, ToolError


class ToolRequest(BaseModel):
    """工具调用请求（docs/02 第 4.2 节）。"""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=64)
    task_id: str = Field(min_length=1, max_length=64)
    project_id: str = Field(min_length=1, max_length=64)
    agent_run_id: str = Field(min_length=1, max_length=64)
    agent: str = Field(min_length=1, max_length=64)
    snapshot_id: str | None = None
    idempotency_key: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResponse(BaseModel):
    """工具调用结果（docs/02 第 4.3 节）。"""

    success: bool
    tool: str
    request_id: str
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    execution_time_ms: int
    audit_id: str | None = None


@dataclass(frozen=True)
class ToolContext:
    """单个工具调用可用的依赖：项目、Git 提供者、路径规则、索引与只读基线。"""

    request: ToolRequest
    project: ProjectInfo
    projects: ProjectDirectory
    git: GitProvider
    rules: PathRules
    store: ContextStore
    retriever: HybridRetriever
    snapshot: ContextSnapshot | None = None
    root: Path | None = None


def require_snapshot(ctx: ToolContext) -> ContextSnapshot:
    """取出快照；缺失说明调用链未完成快照校验。"""
    if ctx.snapshot is None:
        raise ToolError(
            SNAPSHOT_MISMATCH,
            "工具需要上下文快照",
            details={"tool": ctx.request.tool},
        )
    return ctx.snapshot


def require_baseline(ctx: ToolContext) -> tuple[ContextSnapshot, Path]:
    """取出快照与只读基线目录；缺失说明调用链未完成快照校验。"""
    if ctx.snapshot is None or ctx.root is None:
        raise ToolError(
            SNAPSHOT_MISMATCH,
            "工具需要上下文快照与只读基线",
            details={"tool": ctx.request.tool},
        )
    return ctx.snapshot, ctx.root


@dataclass(frozen=True)
class ToolSpec:
    name: str
    permission_level: PermissionLevel
    args_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]
    requires_snapshot: bool = True
    requires_baseline: bool = False
    # 需要做路径越权校验的参数名（通配或具体路径）
    path_fields: tuple[str, ...] = ()
    timeout_seconds: int = 30
    max_result_bytes: int = 512 * 1024
    retryable_errors: tuple[str, ...] = ("RATE_LIMITED", "UPSTREAM_ERROR")


def _build_registry() -> dict[str, ToolSpec]:
    # 函数内导入：工具实现依赖本模块的类型，避免模块级循环导入
    from services.tool_gateway.tools import TOOL_SPECS

    return {spec.name: spec for spec in TOOL_SPECS}


REGISTRY: dict[str, ToolSpec] = _build_registry()
