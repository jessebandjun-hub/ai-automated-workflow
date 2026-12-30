"""MVP 闭环验证的装配：真实临时 Git 仓库 + 真实 ripgrep + 内存持久化 + 脚本化模型。

不依赖 PostgreSQL、Qdrant 与模型密钥，用于在本地把
「任务 → 上下文快照 → 检索证据 → 分析 → 证据校验 → 报告 → 方案 → 审批单」整条链路跑通。
生产实现与本文件的差别只在持久化与模型提供方，编排与校验逻辑完全复用。
"""

from __future__ import annotations

import json
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from packages.common.config import get_settings
from packages.permissions import PlatformPolicy
from packages.schemas.agent import DEFAULT_MIN_CONFIDENCE
from services.agents.base import AgentRunner
from services.agents.memory import InMemoryAgentRunStore
from services.approval.memory import InMemoryApprovalRepository, InMemorySolutionRepository
from services.approval.service import ApprovalService
from services.context.code_search import CodeSearcher
from services.context.document_loader import DocumentLoader
from services.context.embeddings import NullVectorStore
from services.context.git_provider import LocalGitProvider
from services.context.indexer import ContextIndexer
from services.context.memory import InMemoryContextStore, InMemorySnapshotStore
from services.context.repo_cache import RepoCache
from services.context.retriever import HybridRetriever
from services.context.symbol_index import SymbolIndexer
from services.model_gateway.gateway import ModelGateway
from services.model_gateway.providers import ProviderResult
from services.model_gateway.router import ModelCatalog, ModelSpec, ModelTier
from services.model_gateway.usage import TokenUsage
from services.orchestrator.analysis_loop import AnalysisLoop, AnalysisLoopDependencies
from services.project.service import ProjectInfo
from services.task.memory import InMemoryTaskRepository
from services.tool_gateway.dispatcher import ToolGateway, ToolRuntime
from services.tool_gateway.memory import InMemoryAuditSink
from services.tool_gateway.permissions import load_agent_configs
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_CONFIG_DIR = REPO_ROOT / "configs" / "agents"
GIT_AUTHOR = ["-c", "user.name=EDA MVP", "-c", "user.email=mvp@example.com"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *GIT_AUTHOR, *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )


def create_origin(root: Path) -> Path:
    """本地源仓库：两个提交，含代码、文档、敏感文件与应被忽略的目录。"""
    repo = root / "origin"
    for folder in ("src", "docs", "secrets", "node_modules"):
        (repo / folder).mkdir(parents=True, exist_ok=True)

    (repo / "src" / "app.py").write_text(
        "def handler(event):\n    return event\n", encoding="utf-8"
    )
    (repo / "src" / "parser.py").write_text(
        "def parse_payload(raw):\n    return raw.strip()\n", encoding="utf-8"
    )
    (repo / "docs" / "guide.md").write_text("# 指南\n\nhandler 超时处理说明\n", encoding="utf-8")
    (repo / "README.md").write_text("# 项目\n", encoding="utf-8")
    (repo / "secrets" / "token.txt").write_text("handler token\n", encoding="utf-8")
    (repo / "node_modules" / "dep.js").write_text("handler()\n", encoding="utf-8")
    _git(repo, "init", "-b", "develop")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: 初始提交")

    (repo / "src" / "app.py").write_text(
        "def handler(event):\n    return event or None\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "fix: handler 兜底")
    return repo


def append_commit(origin: Path, *, relative: str, content: str, message: str) -> None:
    """在源仓库追加一个提交，用于验证快照失效与增量索引。"""
    target = origin / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(origin, "add", ".")
    _git(origin, "commit", "-m", message)


def make_project(origin: Path) -> ProjectInfo:
    return ProjectInfo(
        id=uuid.uuid4(),
        project_key="project-a",
        name="运营管理平台",
        description="企业运营管理系统",
        repo_provider="local",
        repository_url=str(origin),
        default_branch="develop",
        protected_branches=("main",),
        tech_stack={"language": "python"},
        commands={"test": "pytest"},
        context_config={
            "documents": ["docs/**/*.md", "README.md"],
            "code_include": ["src/**"],
            "ignore": ["node_modules"],
        },
        permissions={"allow_read": True, "allow_write": False},
        limits={"max_token_budget": 200_000, "max_task_concurrency": 3},
        privacy_level="standard",
        config_version=1,
        config_status="active",
        status="active",
    )


class ProjectDirectory:
    """最小 ProjectDirectory 实现：单个已审核生效的项目。"""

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


class ScriptedAnalysisProvider:
    """脚本化模型：按输入生成合规的 AnalysisOutput 与 ArchitectOutput，用于无模型密钥的验证。

    unknown_reference=True 时故意引用不存在的证据，用于验证证据校验会拦住编造引用。
    """

    def __init__(
        self,
        *,
        confidence: float = 0.82,
        max_facts: int = 3,
        unknown_reference: bool = False,
    ) -> None:
        self.confidence = confidence
        self._max_facts = max_facts
        self._unknown_reference = unknown_reference
        self.calls = 0

    async def complete(
        self,
        *,
        model: ModelSpec,
        messages: Sequence[dict[str, str]],
        temperature: float,
        max_tokens: int | None,
    ) -> ProviderResult:
        self.calls += 1
        payload = _extract_payload(messages)
        if "analysis" in payload:
            return self._architect(model=model, payload=payload)
        return self._analysis(model=model, payload=payload)

    def _analysis(self, *, model: ModelSpec, payload: dict[str, Any]) -> ProviderResult:
        evidence = payload.get("evidence", [])
        task = payload.get("task", {})
        snapshot = payload.get("snapshot", {})

        usable = [item for item in evidence if item.get("type") != "git_commit"]
        chosen = usable[: self._max_facts] or evidence[:1]
        facts = [
            {
                "statement": (
                    f"{task.get('title', '任务')} 在 "
                    f"{item.get('path') or item.get('note') or item.get('evidence_id')} "
                    "存在相关实现或说明"
                ),
                "evidence_refs": [item["evidence_id"]],
            }
            for item in chosen
        ]
        if self._unknown_reference:
            facts.append(
                {"statement": "引用了不存在的证据", "evidence_refs": ["ev_does_not_exist"]}
            )

        output = {
            "agent": "analysis",
            "task_id": task.get("task_no", "TASK-1001"),
            "snapshot_id": snapshot.get("snapshot_id", "snap_unknown"),
            "summary": f"围绕 {task.get('title', '任务')} 的分析结论（脚本化模型）",
            "facts": facts,
            "inferences": [
                {
                    "statement": "超时可能由下游响应变慢导致",
                    "basis": "提交历史与文档说明",
                    "verification": "补充链路耗时监控后复测",
                }
            ],
            "open_questions": [] if self.confidence >= 0.6 else ["缺少生产链路耗时数据"],
            "confidence": self.confidence,
            "root_cause": "handler 未设置超时与兜底",
            "impact": ["请求可能长时间挂起"],
            "recommended_actions": ["为 handler 增加超时与兜底返回"],
        }
        return ProviderResult(
            content=json.dumps(output, ensure_ascii=False),
            usage=TokenUsage(prompt=120, completion=80),
            model_name=model.name,
            provider=model.provider,
            duration_ms=5,
        )

    def _architect(self, *, model: ModelSpec, payload: dict[str, Any]) -> ProviderResult:
        evidence = payload.get("evidence", [])
        task = payload.get("task", {})
        snapshot = payload.get("snapshot", {})

        usable = [item for item in evidence if item.get("type") != "git_commit"]
        chosen = usable[: self._max_facts] or evidence[:1]
        target = next((item.get("path") for item in chosen if item.get("path")), "src/app.py")
        output = {
            "agent": "architect",
            "task_id": task.get("task_no", "TASK-1001"),
            "snapshot_id": snapshot.get("snapshot_id", "snap_unknown"),
            "summary": f"围绕 {task.get('title', '任务')} 的技术方案（脚本化模型）",
            "facts": [
                {
                    "statement": (
                        f"{item.get('path') or item.get('note') or item.get('evidence_id')} "
                        "是方案修改范围的现状依据"
                    ),
                    "evidence_refs": [item["evidence_id"]],
                }
                for item in chosen
            ],
            "inferences": [],
            "open_questions": [],
            "confidence": self.confidence,
            "solution": {
                "overview": "为 handler 增加超时与兜底返回",
                "approach": "minimal_change",
                "files_to_modify": [
                    {"path": target, "change_type": "modify", "reason": "补充超时与兜底逻辑"}
                ],
                "steps": [
                    {"order": 1, "action": "补充超时与兜底返回", "target": target},
                    {"order": 2, "action": "补充覆盖超时分支的单元测试", "target": target},
                ],
                "impact": {
                    "scope": f"仅 {target}",
                    "compatibility": "不改变既有接口签名",
                    "performance": "无明显影响",
                    "security": "无新增风险",
                },
                "test_strategy": {
                    "unit": ["覆盖超时与兜底分支"],
                    "integration": [],
                    "manual": ["回归超时场景"],
                },
                "risk_level": "low",
                "risks": [{"item": "兜底返回值可能掩盖下游异常", "mitigation": "记录日志并告警"}],
                "rollback": "回退本次提交即可恢复原行为",
            },
            "requires_human_confirmation": True,
        }
        return ProviderResult(
            content=json.dumps(output, ensure_ascii=False),
            usage=TokenUsage(prompt=150, completion=120),
            model_name=model.name,
            provider=model.provider,
            duration_ms=5,
        )


def _extract_payload(messages: Sequence[dict[str, str]]) -> dict[str, Any]:
    for message in messages:
        content = message.get("content", "")
        if message.get("role") != "user" or not content.startswith("{"):
            continue
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def build_catalog() -> ModelCatalog:
    """本地脚本化模型目录：每个档位一个可用模型，全部标记为本地模型。"""
    return ModelCatalog(
        [
            ModelSpec(
                name=f"scripted-{tier.value}",
                provider="scripted",
                tier=tier,
                local=True,
                enabled=True,
                price_prompt_per_1k=Decimal("0.001"),
                price_completion_per_1k=Decimal("0.002"),
            )
            for tier in ModelTier
        ]
    )


@dataclass
class MvpHarness:
    project: ProjectInfo
    origin: Path
    git: LocalGitProvider
    tasks: InMemoryTaskRepository
    store: InMemoryContextStore
    snapshots: InMemorySnapshotStore
    audit: InMemoryAuditSink
    runs: InMemoryAgentRunStore
    gateway: ToolGateway
    provider: ScriptedAnalysisProvider
    loop: AnalysisLoop
    solutions: InMemorySolutionRepository
    approvals: InMemoryApprovalRepository
    approval_service: ApprovalService


def build_harness(
    workspace: Path,
    *,
    provider: ScriptedAnalysisProvider | None = None,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> MvpHarness:
    """组装闭环所需的全部依赖；workspace 需为空目录。"""
    origin = create_origin(workspace)
    project = make_project(origin)
    cache = RepoCache(
        project_key=project.project_key,
        repository_url=str(origin),
        cache_root=workspace / "cache",
        mirror_root=workspace / "mirror",
    )
    git = LocalGitProvider(cache)
    store = InMemoryContextStore()
    loader = DocumentLoader()
    vector_store = NullVectorStore()
    retriever = HybridRetriever(
        code_searcher=CodeSearcher(),
        vector_store=vector_store,
        symbol_lookup=store,
        loader=loader,
    )
    indexer = ContextIndexer(
        git=git,
        store=store,
        vector_store=vector_store,
        loader=loader,
        symbol_indexer=SymbolIndexer(loader=loader),
    )
    snapshots = InMemorySnapshotStore()
    audit = InMemoryAuditSink()
    runs = InMemoryAgentRunStore()
    directory = ProjectDirectory([project])
    scripted = provider or ScriptedAnalysisProvider()

    gateway = ToolGateway(
        ToolRuntime(
            projects=directory,
            git_factory=lambda _project: git,
            store=store,
            retriever=retriever,
            snapshots=snapshots,
            policy=PlatformPolicy.from_settings(get_settings()),
            agent_configs=load_agent_configs(AGENT_CONFIG_DIR),
            audit=audit,
            rate_limiter=SlidingWindowLimiter(limit=120),
            run_budget=RunBudget(),
        )
    )
    runner = AgentRunner(
        gateway=ModelGateway(catalog=build_catalog(), provider=scripted),
        store=runs,
    )
    tasks = InMemoryTaskRepository({project.project_key: project})
    solutions = InMemorySolutionRepository()
    approvals = InMemoryApprovalRepository()
    approval_service = ApprovalService(approvals=approvals, tasks=tasks, solutions=solutions)
    loop = AnalysisLoop(
        AnalysisLoopDependencies(
            tasks=tasks,
            projects=directory,
            store=store,
            snapshots=snapshots,
            gateway=gateway,
            runner=runner,
            git_factory=lambda _project: git,
            indexer_factory=lambda _project: indexer,
            solutions=solutions,
            approvals=approval_service,
            min_confidence=min_confidence,
        )
    )
    return MvpHarness(
        project=project,
        origin=origin,
        git=git,
        tasks=tasks,
        store=store,
        snapshots=snapshots,
        audit=audit,
        runs=runs,
        gateway=gateway,
        provider=scripted,
        loop=loop,
        solutions=solutions,
        approvals=approvals,
        approval_service=approval_service,
    )
