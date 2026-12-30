"""MVP 闭环的 SQL 适配验证：真实 PostgreSQL（无 Docker 时自动跳过）。

覆盖 TaskService 作为 TaskRepository（通用 transition + 用量累计），
以及 SQL 版的索引、快照、审计、Agent Run 存储、方案版本与审批单。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mvp_harness import (  # noqa: E402
    ScriptedAnalysisProvider,
    build_catalog,
    create_origin,
    make_project,
)

from apps.api.main import app  # noqa: E402
from packages.common.config import get_settings  # noqa: E402
from packages.common.security import TokenClaims, create_access_token  # noqa: E402
from packages.db.models.project import Project  # noqa: E402
from packages.db.session import dispose_engine, get_session_factory  # noqa: E402
from packages.permissions import PlatformRole, ProjectRole  # noqa: E402
from services.approval import (  # noqa: E402
    ApprovalAction,
    ApproverIdentity,
    SqlApprovalRepository,
)
from services.orchestrator.analysis_loop import AnalysisLoop  # noqa: E402
from services.orchestrator.dependencies import build_sql_dependencies  # noqa: E402
from services.orchestrator.runner import consume_one  # noqa: E402
from services.project.service import ProjectInfo  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def isolated_git_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDA_REPO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("EDA_PROJECT_MIRROR_DIR", str(tmp_path / "mirror"))


def _apply_migrations(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDA_DB_DSN", dsn)
    monkeypatch.setenv("EDA_GITLAB_URL", "")
    monkeypatch.setenv("EDA_EMBEDDING_MODEL", "")
    monkeypatch.setenv("EDA_GIT_TOKEN", "")
    asyncio.run(dispose_engine())
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")


async def _create_project(session: AsyncSession, info: ProjectInfo) -> None:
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


async def _run(origin: Path) -> tuple[str, list[str], str, int]:
    info = make_project(origin)
    async with get_session_factory()() as session:
        await _create_project(session, info)

        dependencies = build_sql_dependencies(
            session, model_provider=ScriptedAnalysisProvider(), catalog=build_catalog()
        )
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


async def _run_with_approval(origin: Path) -> tuple[str, list[str], int, int, str]:
    # 同一模块的用例共用库：用独立 project_key 与来源事件，避免与上一个用例冲突
    info = replace(make_project(origin), project_key="project-b")
    async with get_session_factory()() as session:
        await _create_project(session, info)

        dependencies = build_sql_dependencies(
            session, model_provider=ScriptedAnalysisProvider(), catalog=build_catalog()
        )
        task = await dependencies.tasks.create(
            project_key=info.project_key,
            title="handler 超时问题",
            description="线上反馈 handler 偶发超时",
            raw_input="handler 超时问题",
            task_type="analysis",
            priority="normal",
            source_channel="api",
            source_event_id="evt-sql-002",
            constraints=[],
            creator_external_id="user-001",
            creator_name="张三",
            creator_role="developer",
        )
        result = await AnalysisLoop(dependencies).run(task_ref=task.task_no)
        await session.commit()
        assert result.approval is not None
        assert result.solution is not None

        stored = await SqlApprovalRepository(session).list_for_task(task.id)
        decided = await dependencies.approvals.decide(
            str(result.approval.id),
            action=ApprovalAction.APPROVE,
            approver=ApproverIdentity(
                external_id="user-002",
                name="李四",
                platform_role=PlatformRole.DEVELOPER,
                project_roles=frozenset({ProjectRole.APPROVER}),
            ),
            comment="方案可行",
        )
        await session.commit()

        events = await dependencies.tasks.list_events(task.task_no)
        trail = [event.to_status or "" for event in events]
        return task.task_no, trail, len(stored), result.solution.version, decided.decision


def test_sql_dependencies_run_analysis_loop(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)
    origin = create_origin(tmp_path / "sql")

    task_no, trail, status, token_used = asyncio.run(_run(origin))

    assert task_no.startswith("TASK-")
    assert trail == [
        "created",
        "context_loading",
        "analyzing",
        "designing",
        "pending_solution_approval",
    ]
    assert status == "pending_solution_approval"
    assert token_used > 0


def test_sql_dependencies_create_and_decide_solution_approval(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)
    origin = create_origin(tmp_path / "sql-approval")

    task_no, trail, approval_count, solution_version, decision = asyncio.run(
        _run_with_approval(origin)
    )

    assert task_no.startswith("TASK-")
    assert trail == [
        "created",
        "context_loading",
        "analyzing",
        "designing",
        "pending_solution_approval",
        "approved",
    ]
    assert approval_count == 1
    assert solution_version == 1
    assert decision == "approved"


def test_api_worker_restart_and_rework(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _apply_migrations(postgres_dsn, monkeypatch)
    info = replace(make_project(create_origin(tmp_path / "worker")), project_key="worker-it")

    async def exercise() -> None:
        sessions = get_session_factory()
        async with sessions() as session:
            await _create_project(session, info)
        provider = ScriptedAnalysisProvider()

        def factory(session: AsyncSession):
            return build_sql_dependencies(session, model_provider=provider, catalog=build_catalog())

        token = create_access_token(
            TokenClaims("test-admin", "worker-admin", "Test", "platform_admin")
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test/api/v1/",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            response = await client.post(
                "tasks",
                json={
                    "project_key": info.project_key,
                    "title": "handler 超时",
                    "raw_input": "handler 超时",
                    "constraints": ["保持兼容"],
                    "source_event_id": "worker-it-1",
                },
            )
            assert response.status_code == 200, response.text
            ref = "tasks/" + response.json()["task_no"]
            assert (await client.post(ref + "/start")).json()["status"] == "context_loading"
            assert (await client.post(ref + "/start")).status_code == 409
            listed = await client.get(
                "tasks", params={"page": 1, "page_size": 5, "status": "context_loading"}
            )
            assert listed.status_code == 200, listed.text
            assert any(ref.endswith(item["task_no"]) for item in listed.json()["items"])
            for expected in ("analyzing", "designing", "pending_solution_approval"):
                assert await consume_one(sessions, factory=factory)
                state = (await client.get(ref)).json()
                assert state["status"] == expected, state
                # 每个阶段用独立连接池和新依赖，模拟进程重启。
                await dispose_engine()
                sessions = get_session_factory()
            assert not await consume_one(sessions, factory=factory)
            assert "handler" in (await client.get(ref + "/report")).json()["markdown"]
            assert (await client.get(ref + "/context")).json()["git"]["commit"]
            pending = (await client.get("approvals/pending")).json()
            approval = next(item for item in pending if ref.endswith(item["task_no"]))
            path = "approvals/" + approval["id"] + "/reject"
            for _ in range(2):
                decision = await client.post(path, json={"comment": "补充回滚策略"})
                assert decision.json()["decision"] == "rejected", decision.text
            assert await consume_one(sessions, factory=factory)
            runs = (await client.get(ref + "/runs")).json()
            assert [run["agent_type"] for run in runs] == ["analysis", "architect", "architect"]
            assert runs[-1]["input"]["user_input"]["approval_feedback"] == ["补充回滚策略"]
            assert (await client.get(ref)).json()["solution_version"] == 2
            assert (await client.post(ref + "/cancel", json={})).status_code == 200
            assert not await consume_one(sessions, factory=factory)
        await dispose_engine()

    asyncio.run(exercise())
