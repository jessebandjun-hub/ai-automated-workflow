"""MVP 闭环的 SQL 适配验证：真实 PostgreSQL（无 Docker 时自动跳过）。

覆盖 TaskService 作为 TaskRepository（通用 transition + 用量累计），
以及 SQL 版的索引、快照、审计与 Agent Run 存储。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mvp_harness import ScriptedAnalysisProvider, create_origin, make_project  # noqa: E402

from packages.common.config import get_settings  # noqa: E402
from packages.db.models.project import Project  # noqa: E402
from packages.db.session import dispose_engine, get_session_factory  # noqa: E402
from services.orchestrator.analysis_loop import AnalysisLoop  # noqa: E402
from services.orchestrator.dependencies import build_sql_dependencies  # noqa: E402

pytestmark = pytest.mark.integration


def _apply_migrations(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDA_DB_DSN", dsn)
    asyncio.run(dispose_engine())
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")


async def _run(origin: Path) -> tuple[str, list[str], str, int]:
    info = make_project(origin)
    async with get_session_factory()() as session:
        session.add(
            Project(
                project_key=info.project_key,
                name=info.name,
                description=info.description,
                repo_provider=info.repo_provider,
                repository_url=info.repository_url,
                default_branch=info.default_branch,
                protected_branches=list(info.protected_branches),
                tech_stack=info.tech_stack,
                commands=info.commands,
                context_config=info.context_config,
                permissions=info.permissions,
                limits=info.limits,
                privacy_level=info.privacy_level,
                config_version=info.config_version,
                config_status=info.config_status,
                status=info.status,
            )
        )
        await session.commit()

        dependencies = build_sql_dependencies(session, model_provider=ScriptedAnalysisProvider())
        task = await dependencies.tasks.create(
            project_key=info.project_key,
            title="handler 超时问题",
            description="线上反馈 handler 偶发超时",
            raw_input="handler 超时问题",
            task_type="analysis",
            priority="normal",
            source_channel="api",
            source_event_id="evt-sql-001",
            constraints=[],
            creator_external_id="user-001",
            creator_name="张三",
            creator_role="developer",
        )
        result = await AnalysisLoop(dependencies).run(task_ref=task.task_no)
        await session.commit()

        events = await dependencies.tasks.list_events(task.task_no)
        trail = [event.to_status or "" for event in events]
        return task.task_no, trail, result.task.status, result.task.token_used


def test_sql_dependencies_run_analysis_loop(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)
    origin = create_origin(tmp_path / "sql")

    task_no, trail, status, token_used = asyncio.run(_run(origin))

    assert task_no.startswith("TASK-")
    assert trail == ["created", "context_loading", "analyzing", "designing"]
    assert status == "designing"
    assert token_used > 0
