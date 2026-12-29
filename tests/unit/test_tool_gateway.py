"""工具网关：白名单、权限、路径、快照、限流与审计（docs/02 第 4 节）。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from packages.permissions import PlatformPolicy
from services.context.ast_parser import SymbolDefinition
from services.context.code_search import CodeSearcher
from services.context.document_loader import DocumentLoader
from services.context.embeddings import NullVectorStore
from services.context.repo_cache import ChangedFile, CommitInfo, DiffResult
from services.context.retriever import HybridRetriever
from services.context.snapshot import ContextSnapshot
from services.project.service import ProjectInfo
from services.tool_gateway.audit import ToolAuditRecord, sanitize_arguments
from services.tool_gateway.dispatcher import ToolGateway, ToolRuntime
from services.tool_gateway.errors import (
    INDEX_NOT_READY,
    INVALID_ARGUMENT,
    PATH_NOT_AUTHORIZED,
    PERMISSION_DENIED,
    RATE_LIMITED,
    RESULT_TOO_LARGE,
    SNAPSHOT_MISMATCH,
    TOOL_NOT_ALLOWED,
)
from services.tool_gateway.permissions import AgentConfig, load_agent_configs
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter
from services.tool_gateway.registry import ToolRequest

PROJECT_ID = uuid.uuid4()
COMMIT = "f" * 40
TREE = "a" * 40
AGENT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs" / "agents"


def make_project(**overrides: object) -> ProjectInfo:
    fields: dict[str, object] = {
        "id": PROJECT_ID,
        "project_key": "project-a",
        "name": "运营管理平台",
        "description": "企业运营管理系统",
        "repo_provider": "gitlab",
        "repository_url": "https://gitlab.example.com/group/project-a.git",
        "default_branch": "develop",
        "protected_branches": ("main", "master"),
        "tech_stack": {"language": "typescript"},
        "commands": {"test": "pnpm test"},
        "context_config": {
            "documents": ["docs/**/*.md"],
            "code_include": ["src/**"],
            "ignore": ["node_modules"],
        },
        "permissions": {"allow_read": True, "allow_write": False},
        "limits": {"max_task_concurrency": 3},
        "privacy_level": "standard",
        "config_version": 1,
        "config_status": "active",
        "status": "active",
    }
    fields.update(overrides)
    return ProjectInfo(**fields)  # type: ignore[arg-type]


def make_snapshot(**overrides: object) -> ContextSnapshot:
    fields: dict[str, object] = {
        "snapshot_id": "snap_test000000",
        "project_id": PROJECT_ID,
        "branch": "develop",
        "commit": COMMIT,
        "tree_hash": TREE,
        "dirty": False,
        "created_at": datetime.now(UTC),
        "documents": (),
        "index_versions": {"code": "idx_1", "symbol": "sym_1", "document": "doc_1"},
        "tool_versions": {"git": "2.43.0"},
    }
    fields.update(overrides)
    return ContextSnapshot(**fields)  # type: ignore[arg-type]


class FakeProjectDirectory:
    def __init__(self, projects: Sequence[ProjectInfo]) -> None:
        self._projects = {project.project_key: project for project in projects}

    async def get(self, *, project_key: str) -> ProjectInfo | None:
        return self._projects.get(project_key)

    async def list(self, *, active_only: bool = True) -> list[ProjectInfo]:
        return [
            project
            for project in self._projects.values()
            if not active_only or (project.status == "active" and project.config_status == "active")
        ]


class FakeGit:
    def __init__(self, root: Path) -> None:
        self._root = root

    async def sync(self) -> None:
        return None

    async def materialize(self, commit: str) -> Path:
        return self._root

    async def resolve_commit(self, ref: str) -> str:
        return COMMIT

    async def commit_exists(self, commit: str) -> bool:
        return True

    async def tree_hash(self, commit: str) -> str:
        return TREE

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return True

    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]:
        return [
            CommitInfo(
                sha=COMMIT,
                author="张三",
                authored_at="2026-12-29T09:00:00+08:00",
                subject="feat: 初始提交",
            )
        ]

    async def diff(
        self,
        *,
        base: str,
        head: str,
        path_globs: Sequence[str] = (),
        max_bytes: int = 2 * 1024 * 1024,
    ) -> DiffResult:
        return DiffResult(
            text="diff --git a/src/app.py b/src/app.py", truncated=False, size_bytes=42
        )

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]:
        return [ChangedFile(status="M", path="src/app.py")]

    async def version(self) -> str:
        return "git fake"


class FakeSymbolLookup:
    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]:
        return [
            SymbolDefinition(
                name=name, kind="function", path="src/app.py", line_start=1, line_end=2
            )
        ][:limit]


class FakeSnapshots:
    def __init__(self, snapshots: Sequence[ContextSnapshot]) -> None:
        self._snapshots = {snapshot.snapshot_id: snapshot for snapshot in snapshots}

    async def get_snapshot(self, *, snapshot_id: str) -> ContextSnapshot | None:
        return self._snapshots.get(snapshot_id)


class FakeAuditSink:
    def __init__(self) -> None:
        self.records: list[ToolAuditRecord] = []

    async def write(self, record: ToolAuditRecord) -> str | None:
        self.records.append(record)
        return f"audit_{len(self.records)}"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "def handler(event):\n    return event\n", encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\nhandler 说明\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("handler()\n", encoding="utf-8")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "token.txt").write_text("handler token\n", encoding="utf-8")
    return tmp_path


class GatewayFactory:
    """按测试需要组装网关依赖。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.audit = FakeAuditSink()
        self.projects = [make_project()]
        self.snapshots = [make_snapshot()]
        self.agent_configs: Mapping[str, AgentConfig] = load_agent_configs(AGENT_CONFIG_DIR)
        self.rate_limit = 100
        self.run_budget = RunBudget()
        self.max_result_bytes = 524_288

    def build(self) -> ToolGateway:
        retriever = HybridRetriever(
            code_searcher=CodeSearcher(),
            vector_store=NullVectorStore(),
            symbol_lookup=FakeSymbolLookup(),
            loader=DocumentLoader(),
        )
        runtime = ToolRuntime(
            projects=FakeProjectDirectory(self.projects),
            git_factory=lambda project: FakeGit(self.root),
            store=object(),  # type: ignore[arg-type]
            retriever=retriever,
            snapshots=FakeSnapshots(self.snapshots),
            policy=PlatformPolicy(allow_write=False, allow_merge=False, allow_deploy=False),
            agent_configs=self.agent_configs,
            audit=self.audit,
            rate_limiter=SlidingWindowLimiter(limit=self.rate_limit),
            run_budget=self.run_budget,
            max_result_bytes=self.max_result_bytes,
        )
        return ToolGateway(runtime)

    def request(self, tool: str, **arguments: object) -> ToolRequest:
        return ToolRequest(
            tool=tool,
            task_id=str(uuid.uuid4()),
            project_id="project-a",
            agent_run_id=str(uuid.uuid4()),
            agent="analysis",
            snapshot_id="snap_test000000",
            arguments=dict(arguments),
        )


@pytest.fixture
def factory(root: Path) -> GatewayFactory:
    return GatewayFactory(root)


async def test_code_search_returns_evidence_and_audits(factory: GatewayFactory) -> None:
    gateway = factory.build()
    response = await gateway.call(factory.request("code_search", keyword="handler"))

    assert response.success is True
    assert response.audit_id == "audit_1"
    assert response.error is None

    result = response.result or {}
    assert result["total"] >= 1
    match = result["matches"][0]
    assert match["path"] == "src/app.py"
    assert match["commit"] == COMMIT
    assert match["snippet_hash"].startswith("sha256:")

    record = factory.audit.records[0]
    assert record.decision == "allow"
    assert record.error_code is None
    assert record.tool == "code_search"
    assert record.permission_level == "read"


async def test_unregistered_tool_is_denied(factory: GatewayFactory) -> None:
    response = await factory.build().call(factory.request("run_shell", command="rm -rf /"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == TOOL_NOT_ALLOWED
    assert factory.audit.records[0].decision == "deny"
    assert factory.audit.records[0].error_code == TOOL_NOT_ALLOWED


async def test_tool_outside_agent_whitelist_is_denied(factory: GatewayFactory) -> None:
    gateway = factory.build()
    request = factory.request("code_search", keyword="handler")
    response = await gateway.call(request.model_copy(update={"agent": "supervisor"}))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == TOOL_NOT_ALLOWED
    assert factory.audit.records[0].decision == "deny"


async def test_unknown_agent_is_denied(factory: GatewayFactory) -> None:
    gateway = factory.build()
    request = factory.request("code_search", keyword="handler")
    response = await gateway.call(request.model_copy(update={"agent": "shadow"}))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == TOOL_NOT_ALLOWED


@pytest.mark.parametrize(
    "paths",
    [
        ["../etc/passwd"],
        ["/etc/passwd"],
        ["secrets/token.txt"],
        ["node_modules/dep.js"],
        ["credentials.json"],
    ],
)
async def test_unauthorized_paths_are_denied(factory: GatewayFactory, paths: list[str]) -> None:
    response = await factory.build().call(
        factory.request("code_search", keyword="handler", paths=paths)
    )

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == PATH_NOT_AUTHORIZED
    assert response.error["details"]["path"] == paths[0]
    assert factory.audit.records[0].error_code == PATH_NOT_AUTHORIZED


async def test_sensitive_file_never_reaches_results(factory: GatewayFactory) -> None:
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is True
    paths = {match["path"] for match in (response.result or {})["matches"]}
    assert "secrets/token.txt" not in paths
    assert not any(path.startswith("node_modules") for path in paths)


async def test_missing_snapshot_is_rejected(factory: GatewayFactory) -> None:
    gateway = factory.build()
    request = factory.request("code_search", keyword="handler")
    response = await gateway.call(request.model_copy(update={"snapshot_id": None}))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == SNAPSHOT_MISMATCH


async def test_snapshot_of_other_project_is_rejected(factory: GatewayFactory) -> None:
    factory.snapshots = [make_snapshot(project_id=uuid.uuid4())]
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == SNAPSHOT_MISMATCH


async def test_expired_snapshot_is_rejected(factory: GatewayFactory) -> None:
    factory.snapshots = [make_snapshot(created_at=datetime.now(UTC) - timedelta(hours=73))]
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == SNAPSHOT_MISMATCH
    assert response.error["details"]["reason"] == "expired"


async def test_project_not_effective_is_denied(factory: GatewayFactory) -> None:
    factory.projects = [make_project(config_status="pending_review")]
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == PERMISSION_DENIED
    assert factory.audit.records[0].decision == "deny"


async def test_unknown_project_is_rejected(factory: GatewayFactory) -> None:
    gateway = factory.build()
    request = factory.request("code_search", keyword="handler")
    response = await gateway.call(request.model_copy(update={"project_id": "project-x"}))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == INVALID_ARGUMENT


async def test_invalid_arguments_are_rejected(factory: GatewayFactory) -> None:
    response = await factory.build().call(
        factory.request("code_search", keyword="handler", unexpected="value")
    )

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == INVALID_ARGUMENT
    assert response.error["details"]["errors"]


async def test_rate_limit_is_enforced(factory: GatewayFactory) -> None:
    factory.rate_limit = 1
    gateway = factory.build()

    first = await gateway.call(factory.request("code_search", keyword="handler"))
    second = await gateway.call(factory.request("code_search", keyword="handler"))

    assert first.success is True
    assert second.success is False
    assert second.error is not None
    assert second.error["code"] == RATE_LIMITED
    assert second.error["retryable"] is True


async def test_run_budget_limits_calls_per_run(factory: GatewayFactory) -> None:
    factory.agent_configs = {
        "analysis": AgentConfig(
            agent="analysis",
            tools=frozenset({"code_search"}),
            max_tool_calls_per_run=1,
        )
    }
    gateway = factory.build()
    request = factory.request("code_search", keyword="handler")

    first = await gateway.call(request)
    second = await gateway.call(request)

    assert first.success is True
    assert second.success is False
    assert second.error is not None
    assert second.error["code"] == RATE_LIMITED


async def test_oversized_result_is_rejected(factory: GatewayFactory) -> None:
    factory.max_result_bytes = 16
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == RESULT_TOO_LARGE


async def test_project_tools_do_not_require_snapshot(factory: GatewayFactory) -> None:
    gateway = factory.build()
    request = factory.request("project_info").model_copy(
        update={"agent": "project", "snapshot_id": None}
    )

    response = await gateway.call(request)

    assert response.success is True
    assert response.result is not None
    assert response.result["project_id"] == "project-a"
    # 凭证不进入配置，也不进入返回
    assert "token" not in str(response.result).lower()


async def test_symbol_implementation_is_not_ready(factory: GatewayFactory) -> None:
    response = await factory.build().call(
        factory.request("symbol_search", symbol="handler", kind="implementation")
    )

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == INDEX_NOT_READY


async def test_missing_index_version_is_not_ready(factory: GatewayFactory) -> None:
    factory.snapshots = [make_snapshot(index_versions={"symbol": "sym_1"})]
    response = await factory.build().call(factory.request("code_search", keyword="handler"))

    assert response.success is False
    assert response.error is not None
    assert response.error["code"] == INDEX_NOT_READY


async def test_git_tools_use_snapshot_history(factory: GatewayFactory) -> None:
    gateway = factory.build()

    log_response = await gateway.call(factory.request("git_log", max_count=5))
    assert log_response.success is True
    assert log_response.result is not None
    assert log_response.result["commits"][0]["sha"] == COMMIT

    diff_response = await gateway.call(factory.request("git_diff", base=COMMIT))
    assert diff_response.success is True


async def test_audit_arguments_are_sanitized(factory: GatewayFactory) -> None:
    gateway = factory.build()
    await gateway.call(
        factory.request("code_search", keyword="handler", token="super-secret", paths=["src"])
    )

    record = factory.audit.records[0]
    assert record.arguments["token"] == "***"
    assert record.arguments["keyword"] == "handler"


def test_sanitize_arguments_truncates_and_masks() -> None:
    sanitized = sanitize_arguments(
        {
            "password": "p@ss",
            "long": "x" * 5000,
            "items": list(range(100)),
            "flag": True,
        }
    )
    assert sanitized["password"] == "***"
    assert len(sanitized["long"]) == 2000
    assert len(sanitized["items"]) == 50
    assert sanitized["flag"] is True


def test_agent_configs_match_tool_registry() -> None:
    configs = load_agent_configs(AGENT_CONFIG_DIR)
    assert set(configs) == {"supervisor", "project", "analysis", "architect"}
    assert configs["supervisor"].tools == frozenset()
    assert configs["analysis"].max_tool_calls_per_run == 40
    assert configs["project"].max_result_bytes_total == 2 * 1024 * 1024
