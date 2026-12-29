"""工具网关调用链（docs/04 第 5.1 节）。

Schema 校验 → Agent 工具白名单 → 项目权限 → 路径/范围校验 → 快照版本校验 → 限流与预算
→ 执行 → 结果裁剪 → 审计落库。任一环节失败立即返回结构化错误，deny 同样写审计。
任务状态校验在 P2 接入任务服务后补齐（当前只校验 task_id 格式）。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from packages.common import context
from packages.common.errors import (
    AppError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
    UpstreamError,
)
from packages.permissions import PlatformPolicy
from services.context.git_provider import GitProvider
from services.context.retriever import HybridRetriever
from services.context.snapshot import ContextSnapshot, SnapshotProvider, verify_snapshot
from services.context.store import ContextStore
from services.observability import get_logger
from services.project.ignore_rules import PathRules, build_path_rules
from services.project.service import ProjectDirectory, ProjectInfo
from services.tool_gateway.audit import AuditSink, ToolAuditRecord, sanitize_arguments
from services.tool_gateway.errors import (
    INVALID_ARGUMENT,
    PERMISSION_DENIED,
    RATE_LIMITED,
    RESULT_TOO_LARGE,
    SNAPSHOT_MISMATCH,
    TIMEOUT,
    TOOL_NOT_ALLOWED,
    UPSTREAM_ERROR,
    ToolError,
)
from services.tool_gateway.permissions import (
    AgentConfig,
    ensure_agent_tool,
    ensure_project_readable,
    ensure_tool_level_allowed,
)
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter
from services.tool_gateway.registry import (
    REGISTRY,
    ToolContext,
    ToolRequest,
    ToolResponse,
    ToolSpec,
)
from services.tool_gateway.validators import ensure_path_argument

logger = get_logger("services.tool_gateway.dispatcher")

DEFAULT_MAX_RESULT_BYTES = 524_288
DEFAULT_SNAPSHOT_TTL_HOURS = 72


@dataclass(frozen=True)
class ToolRuntime:
    """网关运行依赖：全部以协议注入，便于在不依赖数据库的情况下测试。"""

    projects: ProjectDirectory
    git_factory: Callable[[ProjectInfo], GitProvider]
    store: ContextStore
    retriever: HybridRetriever
    snapshots: SnapshotProvider
    policy: PlatformPolicy
    agent_configs: Mapping[str, AgentConfig]
    audit: AuditSink
    rate_limiter: SlidingWindowLimiter
    run_budget: RunBudget
    max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES
    snapshot_ttl_hours: int = DEFAULT_SNAPSHOT_TTL_HOURS


def _summarize(result: dict[str, Any], size: int) -> dict[str, Any]:
    """审计摘要：只记录条数与大小，不含正文。"""
    summary: dict[str, Any] = {"bytes": size}
    total = result.get("total")
    if isinstance(total, int):
        summary["items"] = total
        return summary
    for value in result.values():
        if isinstance(value, list):
            summary["items"] = len(value)
            break
    return summary


def _to_tool_error(exc: Exception, spec: ToolSpec | None) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, InvalidArgumentError):
        return ToolError(INVALID_ARGUMENT, exc.message, details=exc.details)
    if isinstance(exc, PermissionDeniedError):
        return ToolError(PERMISSION_DENIED, exc.message, details=exc.details)
    if isinstance(exc, NotFoundError):
        return ToolError(INVALID_ARGUMENT, exc.message, details=exc.details)
    if isinstance(exc, RateLimitedError):
        return ToolError(RATE_LIMITED, exc.message)
    if isinstance(exc, UpstreamError):
        return ToolError(UPSTREAM_ERROR, exc.message, retryable=True, details=exc.details)
    if isinstance(exc, AppError):
        return ToolError(UPSTREAM_ERROR, exc.message, retryable=exc.retryable, details=exc.details)
    if isinstance(exc, TimeoutError):
        return ToolError(
            TIMEOUT,
            "工具执行超时",
            retryable=spec is not None and TIMEOUT in spec.retryable_errors,
        )
    logger.error("tool_call_failed", tool=spec.name if spec else None, error=repr(exc))
    return ToolError(
        UPSTREAM_ERROR,
        "工具执行失败",
        retryable=False,
        details={"error": type(exc).__name__},
    )


class ToolGateway:
    """Agent 唯一出口：所有工具调用都必须经过网关。"""

    def __init__(
        self, runtime: ToolRuntime, registry: Mapping[str, ToolSpec] | None = None
    ) -> None:
        self._runtime = runtime
        self._registry = REGISTRY if registry is None else registry

    async def call(self, request: ToolRequest) -> ToolResponse:
        started = time.perf_counter()
        request_id = context.get_request_id() or uuid.uuid4().hex
        spec: ToolSpec | None = None
        project: ProjectInfo | None = None
        result: dict[str, Any] | None = None
        summary: dict[str, Any] = {}
        error: ToolError | None = None

        try:
            spec = self._registry.get(request.tool)
            if spec is None:
                raise ToolError(TOOL_NOT_ALLOWED, "工具未注册", details={"tool": request.tool})

            args = self._validate_args(spec, request)
            agent_config = ensure_agent_tool(
                self._runtime.agent_configs, agent=request.agent, tool=spec.name
            )
            ensure_tool_level_allowed(spec.permission_level)

            project = await self._resolve_project(request)
            ensure_project_readable(project, self._runtime.policy)
            rules = build_path_rules(project.context_config)
            self._validate_paths(spec, args, rules)

            git = self._runtime.git_factory(project)
            snapshot, root = await self._resolve_snapshot(spec, request, project, git)

            self._runtime.rate_limiter.check(f"{project.project_key}:{request.agent}")
            self._runtime.run_budget.check_calls(
                run_id=request.agent_run_id, limit=agent_config.max_tool_calls_per_run
            )

            ctx = ToolContext(
                request=request,
                project=project,
                projects=self._runtime.projects,
                git=git,
                rules=rules,
                store=self._runtime.store,
                retriever=self._runtime.retriever,
                snapshot=snapshot,
                root=root,
            )
            result = await self._execute(spec, ctx, args)

            size = len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
            limit = min(spec.max_result_bytes, self._runtime.max_result_bytes)
            if size > limit:
                raise ToolError(
                    RESULT_TOO_LARGE,
                    "结果超限，请缩小范围",
                    details={"bytes": size, "limit": limit},
                )
            self._runtime.run_budget.add_result_bytes(
                run_id=request.agent_run_id,
                size=size,
                limit=agent_config.max_result_bytes_total,
            )
            summary = _summarize(result, size)
        except Exception as exc:
            error = _to_tool_error(exc, spec)

        elapsed_ms = round((time.perf_counter() - started) * 1000)
        audit_id = await self._audit(request, spec, project, error, summary, elapsed_ms)
        if error is not None:
            return ToolResponse(
                success=False,
                tool=request.tool,
                request_id=request_id,
                error=error.to_payload(),
                execution_time_ms=elapsed_ms,
                audit_id=audit_id,
            )
        return ToolResponse(
            success=True,
            tool=request.tool,
            request_id=request_id,
            result=result,
            execution_time_ms=elapsed_ms,
            audit_id=audit_id,
        )

    # ------------------------------------------------------------------ 各环节
    @staticmethod
    def _validate_args(spec: ToolSpec, request: ToolRequest) -> BaseModel:
        try:
            return spec.args_model.model_validate(request.arguments)
        except ValidationError as exc:
            raise ToolError(
                INVALID_ARGUMENT,
                "参数校验失败",
                details={
                    "errors": [
                        {
                            "loc": ".".join(str(part) for part in error["loc"]),
                            "msg": error["msg"],
                        }
                        for error in exc.errors(include_url=False)
                    ]
                },
            ) from exc

    async def _resolve_project(self, request: ToolRequest) -> ProjectInfo:
        project = await self._runtime.projects.get(project_key=request.project_id)
        if project is None:
            raise ToolError(
                INVALID_ARGUMENT, "项目不存在", details={"project_id": request.project_id}
            )
        return project

    @staticmethod
    def _validate_paths(spec: ToolSpec, args: BaseModel, rules: PathRules) -> None:
        for field in spec.path_fields:
            value = getattr(args, field, None)
            if value is None:
                continue
            items = [value] if isinstance(value, str) else list(value)
            for item in items:
                ensure_path_argument(str(item), rules)

    async def _resolve_snapshot(
        self,
        spec: ToolSpec,
        request: ToolRequest,
        project: ProjectInfo,
        git: GitProvider,
    ) -> tuple[ContextSnapshot | None, Path | None]:
        if not spec.requires_snapshot:
            return None, None
        if not request.snapshot_id:
            raise ToolError(SNAPSHOT_MISMATCH, "缺少 snapshot_id", details={"tool": spec.name})

        snapshot = await self._runtime.snapshots.get_snapshot(snapshot_id=request.snapshot_id)
        if snapshot is None or snapshot.project_id != project.id:
            raise ToolError(
                SNAPSHOT_MISMATCH,
                "快照不存在或不属于该项目",
                details={"snapshot_id": request.snapshot_id},
            )

        validation = await verify_snapshot(
            snapshot, git=git, ttl_hours=self._runtime.snapshot_ttl_hours
        )
        if not validation.valid:
            raise ToolError(
                SNAPSHOT_MISMATCH,
                "快照已失效",
                details={
                    "snapshot_id": snapshot.snapshot_id,
                    "reason": validation.reason,
                    **validation.details,
                },
            )

        root = await git.materialize(snapshot.commit) if spec.requires_baseline else None
        return snapshot, root

    @staticmethod
    async def _execute(spec: ToolSpec, ctx: ToolContext, args: BaseModel) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(spec.handler(ctx, args), timeout=spec.timeout_seconds)
        except TimeoutError as exc:
            raise ToolError(
                TIMEOUT,
                "工具执行超时",
                retryable=TIMEOUT in spec.retryable_errors,
                details={"tool": spec.name, "timeout_seconds": spec.timeout_seconds},
            ) from exc

    async def _audit(
        self,
        request: ToolRequest,
        spec: ToolSpec | None,
        project: ProjectInfo | None,
        error: ToolError | None,
        summary: dict[str, Any],
        elapsed_ms: int,
    ) -> str | None:
        record = ToolAuditRecord(
            tool=request.tool,
            agent=request.agent,
            task_id=request.task_id,
            project_id=str(project.id) if project is not None else request.project_id,
            agent_run_id=request.agent_run_id,
            arguments=sanitize_arguments(request.arguments),
            permission_level=str(spec.permission_level) if spec is not None else "unknown",
            decision="deny" if error is not None else "allow",
            error_code=error.code if error is not None else None,
            result_summary=summary,
            execution_time_ms=elapsed_ms,
            request_id=context.get_request_id(),
            trace_id=context.get_trace_id(),
        )
        try:
            return await self._runtime.audit.write(record)
        except Exception as exc:
            # 审计失败不得影响工具响应
            logger.error("tool_audit_failed", tool=request.tool, error=repr(exc))
            return None
