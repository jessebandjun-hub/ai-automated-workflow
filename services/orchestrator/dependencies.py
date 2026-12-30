"""编排依赖组装（生产路径）：PostgreSQL 持久化 + 工具网关 + 模型网关。

与 scripts/mvp_harness.py 的差别只在持久化与模型提供方：这里全部使用 SQL 实现与 LiteLLM。
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.config import Settings, get_settings
from packages.permissions import PlatformPolicy
from services.agents.base import AgentRunner, SqlAgentRunStore
from services.approval.repository import ApprovalRepository, SolutionRepository
from services.approval.service import ApprovalService
from services.approval.sql import SqlApprovalRepository, SqlSolutionRepository
from services.context.factory import build_git, build_indexer, build_retriever, build_store
from services.context.snapshot import SqlSnapshotStore
from services.model_gateway.gateway import ModelGateway
from services.model_gateway.providers import LiteLLMProvider, ModelProvider
from services.model_gateway.router import load_model_catalog
from services.orchestrator.analysis_loop import AnalysisLoopDependencies
from services.project.service import SqlProjectDirectory
from services.task.repository import TaskRepository
from services.task.service import TaskService
from services.tool_gateway.audit import SqlAuditSink
from services.tool_gateway.dispatcher import ToolGateway, ToolRuntime
from services.tool_gateway.permissions import load_agent_configs
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter


def build_sql_dependencies(
    session: AsyncSession,
    *,
    settings: Settings | None = None,
    model_provider: ModelProvider | None = None,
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
            catalog=load_model_catalog(Path(config.model_config_file)),
            provider=model_provider
            or LiteLLMProvider(timeout_seconds=config.model_timeout_seconds),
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
        approvals=ApprovalService(approvals=approvals, tasks=tasks),
    )
