"""编排依赖组装（生产路径）：PostgreSQL 持久化 + 工具网关 + 模型网关。

与 scripts/mvp_harness.py 的差别只在持久化与模型提供方：这里全部使用 SQL 实现与 LiteLLM。
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.config import Settings, get_settings
from packages.db.models.project import Project
from packages.permissions import PlatformPolicy
from services.agents.base import AgentRunner, SqlAgentRunStore
from services.approval.repository import ApprovalRepository, SolutionRepository
from services.approval.service import ApprovalService
from services.approval.sql import SqlApprovalRepository, SqlSolutionRepository
from services.context.factory import build_git, build_indexer, build_retriever, build_store
from services.context.snapshot import (
    SqlSnapshotStore,
    snapshot_from_row,
    verify_index_versions,
    verify_snapshot,
)
from services.model_gateway.gateway import ModelGateway
from services.model_gateway.providers import LiteLLMProvider, ModelProvider
from services.model_gateway.router import ModelCatalog, load_model_catalog
from services.orchestrator.analysis_loop import AnalysisLoopDependencies
from services.project.service import SqlProjectDirectory
from services.task.repository import TaskRepository
from services.task.service import TaskInfo, TaskService
from services.tool_gateway.audit import SqlAuditSink
from services.tool_gateway.dispatcher import ToolGateway, ToolRuntime
from services.tool_gateway.permissions import load_agent_configs
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter


def build_sql_dependencies(
    session: AsyncSession,
    *,
    settings: Settings | None = None,
    model_provider: ModelProvider | None = None,
    catalog: ModelCatalog | None = None,
) -> AnalysisLoopDependencies:
    """按数据库会话组装闭环依赖；模型默认走 LiteLLM，测试可注入提供方。

    TaskService 在此处按 TaskRepository 协议使用：类型检查即验证 SQL 适配的签名一致性。
    """
    config = settings or get_settings()
    tasks: TaskRepository = TaskService(session)
    solutions: SolutionRepository = SqlSolutionRepository(session)
    approvals: ApprovalRepository = SqlApprovalRepository(session)
    projects = SqlProjectDirectory(session)
    store = build_store(session)
    snapshots = SqlSnapshotStore(session)

    runner = AgentRunner(
        gateway=ModelGateway(
            catalog=catalog or load_model_catalog(Path(config.model_config_file)),
            provider=model_provider
            or LiteLLMProvider(
                timeout_seconds=config.model_timeout_seconds,
                api_base=config.model_api_base,
                api_key=config.model_api_key.get_secret_value(),
            ),
        ),
        store=SqlAgentRunStore(session),
    )
    gateway = ToolGateway(
        ToolRuntime(
            projects=projects,
            git_factory=lambda project: build_git(project, config),
            store=store,
            retriever=build_retriever(session=session, settings=config),
            snapshots=snapshots,
            policy=PlatformPolicy.from_settings(config),
            agent_configs=load_agent_configs(Path(config.agent_config_dir)),
            audit=SqlAuditSink(session),
            rate_limiter=SlidingWindowLimiter(limit=config.tool_rate_limit_per_minute),
            run_budget=RunBudget(),
            max_result_bytes=config.tool_max_result_bytes,
            snapshot_ttl_hours=config.snapshot_ttl_hours,
        )
    )

    async def validate_snapshot(task: TaskInfo) -> bool:
        row = await snapshots.current(task.id, task.current_version, task.snapshot_id)
        if row is None or not task.project_key:
            return False
        snapshot = snapshot_from_row(row)
        project = await projects.get(project_key=task.project_key)
        if (
            project is None
            or project.config_status != "active"
            or project.status != "active"
            or snapshot is None
            or snapshot.project_id != project.id
            or snapshot.branch != project.default_branch
            or row.payload.get("config_version") != project.config_version
        ):
            return False
        git = build_git(project, config)
        try:
            await git.sync()
            if not (
                await verify_snapshot(snapshot, git=git, ttl_hours=config.snapshot_ttl_hours)
            ).valid:
                return False
            if not await verify_index_versions(snapshot, store=store):
                return False
            # 同步期间管理员可能审核通过新配置：锁定并重读项目，确认生效配置未变化。
            locked = await session.scalar(
                select(Project)
                .where(Project.id == project.id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            return (
                locked is not None
                and locked.status == "active"
                and locked.config_status == "active"
                and locked.config_version == project.config_version
                and locked.default_branch == snapshot.branch
            )
        finally:
            await git.aclose()

    return AnalysisLoopDependencies(
        tasks=tasks,
        projects=projects,
        store=store,
        snapshots=snapshots,
        gateway=gateway,
        runner=runner,
        git_factory=lambda project: build_git(project, config),
        indexer_factory=lambda project: build_indexer(
            session=session, settings=config, git=build_git(project, config)
        ),
        solutions=solutions,
        approvals=ApprovalService(
            approvals=approvals,
            tasks=tasks,
            solutions=solutions,
            validate_snapshot=validate_snapshot,
        ),
    )
