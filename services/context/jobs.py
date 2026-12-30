"""持久化的手动索引请求，借用 project_indexes 的 sync 类型。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.common.config import get_settings
from packages.common.errors import StateConflictError
from packages.db.models.context import ProjectIndex
from packages.db.models.project import Project
from services.context.factory import build_git, build_indexer
from services.context.locking import claim_project
from services.context.store import SqlContextStore
from services.observability import get_logger
from services.project.ignore_rules import build_path_rules
from services.project.service import ProjectService

logger = get_logger("services.context.jobs")


async def _build(session: AsyncSession, key: str, job: ProjectIndex) -> list[str]:
    project = await ProjectService(session).get_project(key)
    if (
        project.status != "active"
        or project.config_status != "active"
        or job.stats.get("config_version") != project.config_version
    ):
        raise StateConflictError("项目配置已变化，请重新同步")
    settings = get_settings()
    git = build_git(project, settings)
    try:
        await git.sync()
        if await git.resolve_commit(job.branch) != job.commit_sha:
            raise StateConflictError("分支已更新，请重新同步")
        result = await build_indexer(session=session, settings=settings, git=git).build(
            project_id=job.project_id,
            branch=job.branch,
            commit=job.commit_sha,
            rules=build_path_rules(project.context_config),
            full=bool(job.stats["full"]),
        )
        return result.failed_types
    finally:
        await git.aclose()


async def consume_index(sessions: async_sessionmaker[AsyncSession]) -> bool:
    async with sessions.begin() as session:
        candidates = await session.execute(
            select(ProjectIndex.id, ProjectIndex.project_id, Project.project_key)
            .join(Project, Project.id == ProjectIndex.project_id)
            .where(ProjectIndex.index_type == "sync", ProjectIndex.status == "running")
            .order_by(ProjectIndex.created_at)
            .limit(100)
        )
        for job_id, project_id, key in candidates:
            if not await claim_project(session, project_id):
                continue
            job = await session.get(ProjectIndex, job_id)
            if job is None or job.status != "running":
                return False
            stats = dict(job.stats)
            error = None
            try:
                async with session.begin_nested(), asyncio.timeout(1800):
                    failed = await _build(session, key, job)
                    if failed:
                        error = "索引失败：" + ", ".join(failed)
            except Exception as exc:
                logger.error("project_index_failed", project=key, error=type(exc).__name__)
                error = (
                    exc.message
                    if isinstance(exc, StateConflictError)
                    else "索引失败，请检查 Worker 日志"
                )
            await SqlContextStore(session).finish_index(
                index_id=job_id, status="failed" if error else "succeeded", stats=stats, error=error
            )
            return True
    return False
