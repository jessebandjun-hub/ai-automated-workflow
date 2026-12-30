"""SQL 阶段调度。任务状态即持久队列，状态、事件、结果在同一事务中提交。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import make_transient

from packages.common.config import get_settings
from packages.common.errors import AppError
from packages.db.models.agent import AgentRun
from packages.db.models.audit import AuditLog
from packages.db.models.task import Task
from packages.schemas.evidence import Evidence
from services.agents.analysis import AnalysisOutput
from services.agents.evidence import EvidenceReport
from services.context.locking import claim_project
from services.context.snapshot import (
    SqlSnapshotStore,
    snapshot_from_row,
    verify_index_versions,
    verify_snapshot,
)
from services.model_gateway.errors import BudgetExceededError, ModelUnavailableError
from services.observability import get_logger
from services.orchestrator.analysis_loop import AnalysisLoop, AnalysisLoopDependencies
from services.orchestrator.dependencies import build_sql_dependencies
from services.orchestrator.errors import SnapshotInvalidatedError
from services.task.service import TaskInfo, TaskService
from services.task.state_machine import TaskStatus

logger = get_logger("services.orchestrator.runner")
RUNNABLE = (TaskStatus.CONTEXT_LOADING, TaskStatus.ANALYZING, TaskStatus.DESIGNING)
DependencyFactory = Callable[[AsyncSession], AnalysisLoopDependencies]


async def _advance(session: AsyncSession, task: TaskInfo, deps: AnalysisLoopDependencies) -> None:
    loop = AnalysisLoop(deps)
    context = await loop.restore_context(task)
    if task.status == TaskStatus.CONTEXT_LOADING:
        await loop.load_context(context)
        return
    if task.status == TaskStatus.ANALYZING and task.snapshot_id is None:
        await loop.resume_prepare(task_ref=task.task_no, actor_id="worker")
        return

    row = await SqlSnapshotStore(session).current(task.id, task.current_version, task.snapshot_id)
    snapshot = snapshot_from_row(row) if row else None
    git = deps.git_factory(context.project)
    # 阶段可能在另一台 Worker 上执行，不能依赖上一进程的本地缓存。
    await git.sync()
    if (
        row is None
        or snapshot is None
        or snapshot.project_id != context.project.id
        or snapshot.branch != context.project.default_branch
        or row.payload.get("config_version") != context.project.config_version
        or not (
            await verify_snapshot(snapshot, git=git, ttl_hours=get_settings().snapshot_ttl_hours)
        ).valid
        or not await verify_index_versions(snapshot, store=deps.store)
    ):
        await deps.tasks.transition(
            task.task_no,
            TaskStatus.BLOCKED,
            actor_type="system",
            actor_id="worker",
            expected_version=task.version,
            payload={
                "reason": "snapshot_changed",
                "open_questions": ["基线、配置或索引已变化，请确认后重新分析"],
            },
        )
        return
    context.snapshot = snapshot
    context.git = git
    if task.status == TaskStatus.ANALYZING:
        # 报告与分析记录 ID 由 finalize 写入快照绑定结果，驳回返工不再请求 Analysis Agent。
        await loop.analyze(context)
        await loop.finalize(context)
        return

    run_id = row.payload.get("analysis_run_id")
    run = await session.get(AgentRun, uuid.UUID(run_id)) if run_id else None
    if (
        run is None
        or run.task_id != task.id
        or run.task_version != task.current_version
        or run.snapshot_id != task.snapshot_id
        or run.status != "succeeded"
        or run.agent_type != "analysis"
        or not run.output
    ):
        await deps.tasks.transition(
            task.task_no,
            TaskStatus.BLOCKED,
            actor_type="system",
            actor_id="worker",
            expected_version=task.version,
            payload={
                "reason": "missing_analysis",
                "open_questions": ["缺少对应版本的报告，请重新分析"],
            },
        )
        return
    context.output = AnalysisOutput.model_validate(run.output)
    context.evidence = {
        item["evidence_id"]: Evidence.model_validate(item) for item in run.input["evidence"]
    }
    context.verification = EvidenceReport(
        checked=row.payload["checked"], referenced=row.payload["referenced"]
    )
    context.report = row.payload["report"]
    context.agent_run_id = run.id
    await loop.design(context)
    await loop.request_approval(context)


async def _execute(session: AsyncSession, task: TaskInfo, factory: DependencyFactory) -> None:
    # 回滚失败节点的部分产物，不丢失此前已提交的检查点、工具审计与已计费用量。
    session.info["stage_audits"] = []
    failed_run: AgentRun | None = None
    failed_audits: list[AuditLog] = []
    usage = (0, Decimal(0))
    try:
        async with session.begin_nested():
            try:
                async with asyncio.timeout(1800):
                    await _advance(session, task, factory(session))
            except Exception:
                run = session.info.pop("stage_run", None)
                if session.is_active and isinstance(run, AgentRun) and run.status != "running":
                    failed_run = run
                    session.expunge(run)
                    usage = (
                        int(run.token_usage.get("total", 0)),
                        Decimal(str(run.token_usage.get("cost", 0))),
                    )
                if session.is_active:
                    for audit in session.info.pop("stage_audits", []):
                        if isinstance(audit, AuditLog) and audit in session:
                            failed_audits.append(audit)
                            session.expunge(audit)
                raise
    except Exception as exc:
        logger.error(
            "worker_step_failed", task=task.task_no, stage=task.status, error=type(exc).__name__
        )
        service = TaskService(session)
        current = await service.get(task.task_no)
        changed = current.version != task.version or current.status != task.status
        if failed_run is not None:
            # 原插入已随保存点回滚，重新插入执行记录，保留实际计费。
            make_transient(failed_run)
            session.add(failed_run)
        for audit in failed_audits:
            # 审计只增不改：工具调用已经发生，阶段回滚不能丢掉这些记录。
            make_transient(audit)
            audit.id = None  # type: ignore[assignment]
            session.add(audit)
        if usage[0]:
            current = await service.record_usage(task.task_no, tokens=usage[0], cost=usage[1])
        if changed:
            return  # 用户取消等并发操作优先。
        message = exc.message if isinstance(exc, AppError) else "任务执行失败，请检查 Worker 日志"
        blocked = isinstance(
            exc, (BudgetExceededError, ModelUnavailableError, SnapshotInvalidatedError)
        )
        if isinstance(exc, BudgetExceededError):
            hint = "预算不足，请联系管理员调整后再继续"
        elif isinstance(exc, ModelUnavailableError):
            hint = "模型不可用，请检查 high 档配置与模型服务后继续"
        elif isinstance(exc, SnapshotInvalidatedError):
            hint = "基线或配置已变化，请确认后重新分析"
        else:
            hint = ""
        payload: dict[str, object] = {
            "stage": task.status,
            "error": message,
            "error_code": getattr(exc, "code", type(exc).__name__),
            "open_questions": [hint] if blocked else [],
        }
        if isinstance(exc, SnapshotInvalidatedError):
            payload["reason"] = "snapshot_changed"
        await service.transition(
            task.task_no,
            TaskStatus.BLOCKED if blocked else TaskStatus.FAILED,
            actor_type="system",
            actor_id="worker",
            expected_version=current.version,
            payload=payload,
        )


async def consume_one(
    sessions: async_sessionmaker[AsyncSession],
    *,
    factory: DependencyFactory = build_sql_dependencies,
) -> bool:
    """只领取一个阶段；不持有任务行锁等待模型，允许用户在执行期间取消。

    按项目维度挑选最早可运行任务：某一繁忙项目的排队任务不会饿死其他项目。
    """
    async with sessions.begin() as session:
        project_ids = await session.execute(
            select(Task.project_id)
            .where(Task.status.in_(RUNNABLE), Task.project_id.is_not(None))
            .group_by(Task.project_id)
            .order_by(func.min(Task.updated_at), Task.project_id)
        )
        for project_id in project_ids.scalars().all():
            if project_id is None or not await claim_project(session, project_id):
                continue
            candidates = await session.execute(
                select(Task.task_no, Task.version)
                .where(Task.status.in_(RUNNABLE), Task.project_id == project_id)
                .order_by(Task.updated_at, Task.task_no)
                .limit(10)
            )
            for ref, version in candidates:
                task = await TaskService(session).get(ref)
                if (
                    task.status not in RUNNABLE
                    or task.version != version
                    or task.project_id != project_id
                ):
                    continue
                await _execute(session, task, factory)
                return True
            return False
    return False
