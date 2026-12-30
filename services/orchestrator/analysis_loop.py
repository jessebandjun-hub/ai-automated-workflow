"""分析闭环编排（P2-8）：步骤化实现，顺序执行与 LangGraph 编排共用同一套步骤。

任务 → 上下文加载（索引 + 快照）→ 检索证据（工具网关）→ Analysis Agent（模型网关）
→ 证据校验 → 报告 → Architect Agent 方案设计（P3-1）→ 方案审批闸门（P3-4）。

失败与降级：
- 上下文加载或分析阶段出现异常：任务转 failed，事件记录阶段与错误码；
- 证据校验未通过：任务转 failed，不进入方案阶段；
- 置信度低于阈值：任务转 blocked，等待人工补充；
- 方案设计或创建审批单出现异常：任务转 failed，事件记录阶段与错误码；
- 正常完成：任务转 pending_solution_approval，等待人工审批。

编排器只依赖协议（TaskRepository / ContextStore / SnapshotSink / ProjectDirectory /
SolutionRepository / ApprovalService），因此可以在没有数据库与模型密钥的环境里跑通闭环。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol, cast

from packages.common.errors import AppError, InvalidArgumentError, NotFoundError, StateConflictError
from packages.schemas.agent import DEFAULT_MIN_CONFIDENCE
from packages.schemas.evidence import Evidence, make_evidence_id
from services.agents.analysis import ANALYSIS_SPEC, AnalysisOutput
from services.agents.architect import ARCHITECT_SPEC, ArchitectOutput
from services.agents.base import AgentRunner
from services.agents.evidence import EvidenceReport, verify_evidence
from services.approval.repository import ApprovalInfo, SolutionInfo, SolutionRepository
from services.approval.service import STAGE_SOLUTION_APPROVAL, ApprovalService
from services.context.git_provider import GitProvider
from services.context.indexer import ContextIndexer, SyncResult
from services.context.snapshot import ContextSnapshot, build_snapshot, snapshot_uuid
from services.context.store import ContextStore
from services.model_gateway.budget import TaskBudget
from services.observability import get_logger
from services.orchestrator.errors import LoopStepError, SnapshotInvalidatedError
from services.project.ignore_rules import PathRules, build_path_rules
from services.project.service import ProjectDirectory, ProjectInfo
from services.reporting.analysis_report import render_analysis_report
from services.task.repository import TaskRepository
from services.task.service import TaskInfo
from services.task.state_machine import TaskStatus
from services.tool_gateway.dispatcher import ToolGateway
from services.tool_gateway.errors import SNAPSHOT_MISMATCH
from services.tool_gateway.registry import ToolRequest

logger = get_logger("services.orchestrator.analysis_loop")

STAGE_CONTEXT_LOADING = "context_loading"
STAGE_ANALYZING = "analyzing"
STAGE_EVIDENCE_VERIFICATION = "evidence_verification"
STAGE_DESIGNING = "designing"
MAX_SNIPPET_CHARS = 800
MAX_RECENT_COMMITS = 10

# 检索关键词：标识符与中文词组
_TOKEN_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,8}")


class SnapshotSink(Protocol):
    """快照保存与读取；SQL 实现见 services/context/snapshot.py。"""

    async def save(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        stage: str,
        snapshot: ContextSnapshot,
        payload: dict[str, Any] | None = None,
    ) -> Any: ...

    async def get_snapshot(self, *, snapshot_id: str) -> ContextSnapshot | None: ...

    async def update_payload(
        self, *, task_id: uuid.UUID, task_version: int, snapshot_id: str, payload: Mapping[str, Any]
    ) -> bool:
        """合并快照绑定的持久化结果（报告、分析记录 ID 等），供所有入口共用。"""
        ...


@dataclass(frozen=True)
class AnalysisLoopDependencies:
    tasks: TaskRepository
    projects: ProjectDirectory
    store: ContextStore
    snapshots: SnapshotSink
    gateway: ToolGateway
    runner: AgentRunner
    git_factory: Callable[[ProjectInfo], GitProvider]
    indexer_factory: Callable[[ProjectInfo], ContextIndexer]
    solutions: SolutionRepository
    approvals: ApprovalService
    min_confidence: float = DEFAULT_MIN_CONFIDENCE


@dataclass(frozen=True)
class AnalysisLoopResult:
    task: TaskInfo
    snapshot: ContextSnapshot
    evidence: dict[str, Evidence]
    tool_calls: int
    output: AnalysisOutput | None = None
    verification: EvidenceReport | None = None
    report: str | None = None
    token_usage: dict[str, Any] = field(default_factory=dict)
    agent_run_id: uuid.UUID | None = None
    solution: SolutionInfo | None = None
    approval: ApprovalInfo | None = None


@dataclass
class LoopContext:
    """闭环运行期上下文：跨步骤传递；含不可序列化对象，不进入检查点。"""

    task_ref: str
    actor: str
    task: TaskInfo
    project: ProjectInfo
    rules: PathRules
    git: GitProvider | None = None
    snapshot: ContextSnapshot | None = None
    evidence: dict[str, Evidence] = field(default_factory=dict)
    tool_calls: int = 0
    keywords: list[str] = field(default_factory=list)
    tool_run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    output: AnalysisOutput | None = None
    verification: EvidenceReport | None = None
    report: str | None = None
    token_usage: dict[str, Any] = field(default_factory=dict)
    agent_run_id: uuid.UUID | None = None
    design: ArchitectOutput | None = None
    design_run_id: uuid.UUID | None = None
    solution: SolutionInfo | None = None
    approval: ApprovalInfo | None = None


def _merge_usage(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    """合并多轮 Agent 用量：数值项累加，其余以最新一次为准。"""
    merged: dict[str, Any] = dict(base)
    for key, value in extra.items():
        current = merged.get(key, 0)
        if isinstance(value, int | float) and isinstance(current, int | float):
            merged[key] = current + value
        else:
            merged[key] = value
    return merged


def derive_keywords(text: str, *, limit: int = 3) -> list[str]:
    """优先保留代码标识符，再从去掉问句和连接词的中文短语中提取线索。"""
    cleaned = re.sub(
        r"请帮我|帮我|排查一下|看一下|为什么|怎么回事|如何|能否|请问|出现了|没有|导致|之后|点击|页面|[在的后时了]",
        " ",
        text,
    )
    tokens = list(dict.fromkeys(_TOKEN_PATTERN.findall(cleaned)))
    tokens.sort(key=lambda word: not word.isascii())
    return [word[:128] for word in tokens[: max(0, limit)]]


class AnalysisLoop:
    """把任务推进到「方案待审批」：产出证据、结论、校验结果、报告、方案版本与审批单。

    步骤（prepare / load_context / analyze / finalize / design / request_approval）可单独调用，
    供 LangGraph 编排（services/orchestrator/graph.py）作为节点复用。
    """

    def __init__(self, dependencies: AnalysisLoopDependencies) -> None:
        self._deps = dependencies

    async def run(self, *, task_ref: str, actor_id: str | None = None) -> AnalysisLoopResult:
        """顺序执行全部步骤。"""
        context = await self.prepare(task_ref=task_ref, actor_id=actor_id)
        await self.load_context(context)
        await self.analyze(context)
        result = await self.finalize(context)
        if result.task.status != TaskStatus.DESIGNING.value:
            return result
        await self.design(context)
        return await self.request_approval(context)

    # ------------------------------------------------------------------ 步骤
    async def prepare(self, *, task_ref: str, actor_id: str | None = None) -> LoopContext:
        """校验任务与项目，并把任务推进到 context_loading。"""
        task = await self._deps.tasks.get(task_ref)
        if task.status != TaskStatus.CREATED.value:
            raise StateConflictError(
                "只有 created 状态的任务可以进入分析闭环",
                details={"task_no": task.task_no, "status": task.status},
            )
        if task.project_key is None:
            raise InvalidArgumentError(
                "任务未关联项目，无法加载上下文", details={"task_no": task.task_no}
            )
        project = await self._deps.projects.get(project_key=task.project_key)
        if project is None:
            raise NotFoundError("项目不存在", details={"project_key": task.project_key})

        actor = actor_id or "orchestrator"
        task = await self._deps.tasks.transition(
            task.task_no,
            TaskStatus.CONTEXT_LOADING,
            actor_type="system",
            actor_id=actor,
            payload={"project_key": project.project_key},
        )
        return LoopContext(
            task_ref=task.task_no,
            actor=actor,
            task=task,
            project=project,
            rules=build_path_rules(project.context_config),
        )

    async def restore_context(self, task: TaskInfo) -> LoopContext:
        """重建已启动阶段的运行期对象，不重复发送 START 事件。"""
        if not task.project_key:
            raise InvalidArgumentError("请先关联项目")
        project = await self._deps.projects.get(project_key=task.project_key)
        if project is None or project.status != "active" or project.config_status != "active":
            raise InvalidArgumentError("项目未生效，无法执行任务")
        return LoopContext(
            task.task_no, "worker", task, project, build_path_rules(project.context_config)
        )

    async def _user_input(self, task_ref: str) -> dict[str, list[str]]:
        inputs: dict[str, list[str]] = {
            "constraints": [],
            "supplements": [],
            "approval_feedback": [],
        }
        cursor: int | None = None
        while True:
            events = await self._deps.tasks.list_events(task_ref, after_id=cursor, limit=100)
            for event in events:
                data = event.payload
                if event.to_status == TaskStatus.CREATED:
                    inputs["constraints"].extend(data.get("constraints", []))
                if event.from_status == TaskStatus.BLOCKED and data.get("supplement"):
                    inputs["supplements"].append(data["supplement"])
                if data.get("decision") == "rejected" and data.get("comment"):
                    inputs["approval_feedback"].append(data["comment"])
            if len(events) < 100:
                return inputs
            cursor = events[-1].id

    async def load_context(self, context: LoopContext) -> None:
        """同步仓库、增量索引、生成并保存快照，把任务推进到 analyzing。"""
        try:
            snapshot, sync = await self._prepare_context(context)
        except Exception as exc:
            await self._fail(
                context.task_ref, stage=STAGE_CONTEXT_LOADING, exc=exc, actor=context.actor
            )
            raise

        context.snapshot = snapshot
        context.task = await self._deps.tasks.transition(
            context.task_ref,
            TaskStatus.ANALYZING,
            actor_type="system",
            actor_id=context.actor,
            snapshot_id=snapshot_uuid(snapshot.snapshot_id),
            expected_version=context.task.version,
            payload={
                "snapshot_id": snapshot.snapshot_id,
                "branch": snapshot.branch,
                "commit": snapshot.commit,
                "index_versions": snapshot.index_versions,
                "changed_files": sync.changed_files,
                "failed_indexes": sync.failed_types,
            },
        )

    async def analyze(self, context: LoopContext) -> None:
        """检索证据（工具网关）→ Analysis Agent（模型网关）→ 证据校验。"""
        snapshot = self._require_snapshot(context)
        git = self._require_git(context)
        project = context.project
        task = context.task

        try:
            inputs = await self._user_input(context.task_ref)
            hints = inputs["supplements"][-1:]
            context.keywords = derive_keywords(
                " ".join([*hints, task.title, task.description or ""])
            ) or [task.title.strip()[:128]]
            # 项目上下文：项目信息 + 文档检索（project Agent 白名单）
            project_info = await self._call_tool(
                context, tool="project_info", agent="project", arguments={}
            )
            for keyword in context.keywords:
                result = await self._call_tool(
                    context,
                    tool="document_search",
                    agent="project",
                    arguments={"keyword": keyword, "max_results": 10},
                )
                self._collect(context.evidence, result)

            # 代码证据：关键词、符号定义与提交历史（analysis Agent 白名单）
            for keyword in context.keywords:
                result = await self._call_tool(
                    context,
                    tool="code_search",
                    agent="analysis",
                    arguments={"keyword": keyword, "max_results": 20},
                )
                self._collect(context.evidence, result)

            result = await self._call_tool(
                context,
                tool="symbol_search",
                agent="analysis",
                arguments={
                    "symbol": context.keywords[0],
                    "kind": "definition",
                    "max_results": 20,
                },
            )
            self._collect(context.evidence, result)

            log_result = await self._call_tool(
                context,
                tool="git_log",
                agent="analysis",
                arguments={"max_count": MAX_RECENT_COMMITS},
            )
            self._collect_commits(context.evidence, log_result)

            agent_result = await self._deps.runner.run(
                spec=ANALYSIS_SPEC,
                task_id=task.id,
                task_version=task.current_version,
                payload={
                    "user_input": inputs,
                    **self._build_payload(
                        task=task,
                        project=project,
                        snapshot=snapshot,
                        evidence=context.evidence,
                        project_info=project_info,
                        commits=log_result.get("commits", []),
                    ),
                },
                snapshot_id=snapshot_uuid(snapshot.snapshot_id),
                privacy_level=project.privacy_level,
                budget=TaskBudget(token_budget=task.token_budget, token_used=task.token_used),
                tool_calls=context.tool_calls,
            )
            output = cast(AnalysisOutput, agent_result.output)
            verification = await verify_evidence(
                snapshot=snapshot,
                root=await git.materialize(snapshot.commit),
                rules=context.rules,
                evidence=context.evidence,
                outputs=[output],
                git=git,
            )
        except Exception as exc:
            await self._fail(context.task_ref, stage=STAGE_ANALYZING, exc=exc, actor=context.actor)
            raise

        context.output = output
        context.verification = verification
        context.token_usage = dict(agent_result.token_usage)
        context.agent_run_id = agent_result.run_id

    async def finalize(self, context: LoopContext) -> AnalysisLoopResult:
        """累计用量、生成报告，并按校验结果与置信度决定任务去向。"""
        snapshot = self._require_snapshot(context)
        output = context.output
        verification = context.verification
        if output is None or verification is None:
            raise LoopStepError("分析步骤尚未完成", details={"task": context.task_ref})

        context.task = await self._deps.tasks.record_usage(
            context.task_ref,
            tokens=int(context.token_usage.get("total", 0)),
            cost=Decimal(str(context.token_usage.get("cost", 0))),
        )

        if not verification.ok:
            context.task = await self._deps.tasks.transition(
                context.task_ref,
                TaskStatus.FAILED,
                actor_type="system",
                actor_id=context.actor,
                payload={
                    "stage": STAGE_EVIDENCE_VERIFICATION,
                    "error": "证据校验未通过",
                    "issues": [
                        {
                            "evidence_id": issue.evidence_id,
                            "reason": issue.reason,
                            "detail": issue.detail,
                        }
                        for issue in verification.issues
                    ],
                },
            )
            return self._result(context)

        context.report = render_analysis_report(
            task=context.task,
            snapshot=snapshot,
            output=output,
            evidence=context.evidence,
            verification=verification,
        )
        await self._deps.snapshots.update_payload(
            task_id=context.task.id,
            task_version=context.task.current_version,
            snapshot_id=snapshot.snapshot_id,
            payload={
                # 只持久化已通过校验的分析，驳回返工不再请求 Analysis Agent。
                "report": context.report,
                "analysis_run_id": str(context.agent_run_id) if context.agent_run_id else None,
                "checked": verification.checked,
                "referenced": verification.referenced,
            },
        )

        if output.confidence < self._deps.min_confidence:
            context.task = await self._deps.tasks.transition(
                context.task_ref,
                TaskStatus.BLOCKED,
                actor_type="system",
                actor_id=context.actor,
                payload={
                    "stage": STAGE_ANALYZING,
                    "reason": "low_confidence",
                    "confidence": output.confidence,
                    "open_questions": output.open_questions,
                },
            )
            return self._result(context)

        context.task = await self._deps.tasks.transition(
            context.task_ref,
            TaskStatus.DESIGNING,
            actor_type="system",
            actor_id=context.actor,
            payload={
                "stage": STAGE_ANALYZING,
                "facts": len(output.facts),
                "evidence": len(context.evidence),
                "confidence": output.confidence,
                "report_chars": len(context.report),
            },
        )
        return self._result(context)

    async def design(self, context: LoopContext) -> None:
        """调 Architect Agent 产出方案，并落一条方案版本（任务 solution_version +1）。"""
        snapshot = self._require_snapshot(context)
        task = context.task
        output = context.output
        if output is None or context.verification is None:
            raise LoopStepError("分析步骤尚未完成", details={"task": context.task_ref})
        if task.status != TaskStatus.DESIGNING.value:
            raise StateConflictError(
                "只有 designing 状态的任务可以生成方案",
                details={"task_no": task.task_no, "status": task.status},
            )

        try:
            agent_result = await self._deps.runner.run(
                spec=ARCHITECT_SPEC,
                task_id=task.id,
                task_version=task.current_version,
                payload={
                    "user_input": await self._user_input(context.task_ref),
                    **self._build_design_payload(
                        task=task,
                        project=context.project,
                        snapshot=snapshot,
                        output=output,
                        evidence=context.evidence,
                    ),
                },
                snapshot_id=snapshot_uuid(snapshot.snapshot_id),
                privacy_level=context.project.privacy_level,
                budget=TaskBudget(token_budget=task.token_budget, token_used=task.token_used),
            )
            design = cast(ArchitectOutput, agent_result.output)
            if any(
                ref not in context.evidence for fact in design.facts for ref in fact.evidence_refs
            ):
                raise LoopStepError("方案引用了未经验证的证据", details={"task": task.task_no})
            context.task = await self._deps.tasks.record_usage(
                context.task_ref,
                tokens=int(agent_result.token_usage.get("total", 0)),
                cost=Decimal(str(agent_result.token_usage.get("cost", 0))),
            )
            # 方案版本 +1 与方案落库都带乐观锁，任务状态保持 designing
            context.task = await self._deps.tasks.bump_solution_version(
                context.task_ref, expected_version=context.task.version
            )
            solution = await self._deps.solutions.create(
                task_id=context.task.id,
                version=context.task.solution_version,
                agent_run_id=agent_result.run_id,
                snapshot_id=snapshot_uuid(snapshot.snapshot_id),
                content=design.model_dump(mode="json"),
                context_snapshot=snapshot.to_payload(),
                confidence=design.confidence,
                risk_level=design.solution.risk_level,
            )
        except Exception as exc:
            await self._fail(context.task_ref, stage=STAGE_DESIGNING, exc=exc, actor=context.actor)
            raise

        context.design = design
        context.design_run_id = agent_result.run_id
        context.solution = solution
        context.token_usage = _merge_usage(context.token_usage, agent_result.token_usage)

    async def request_approval(self, context: LoopContext) -> AnalysisLoopResult:
        """创建方案审批单（幂等）并把任务转入 pending_solution_approval。"""
        solution = context.solution
        if solution is None:
            raise LoopStepError("方案尚未生成", details={"task": context.task_ref})
        task = context.task

        try:
            approval = await self._deps.approvals.create_solution_approval(
                task_id=task.id,
                task_version=task.current_version,
                solution_id=solution.id,
                solution_version=solution.version,
                snapshot_id=solution.snapshot_id,
                requester_id=task.creator_external_id or context.actor,
            )
            context.task = await self._deps.tasks.transition(
                context.task_ref,
                TaskStatus.PENDING_SOLUTION_APPROVAL,
                actor_type="system",
                actor_id=context.actor,
                approval_id=str(approval.id),
                expected_version=task.version,
                payload={
                    "stage": STAGE_SOLUTION_APPROVAL,
                    "approval_id": str(approval.id),
                    "solution_version": solution.version,
                    "snapshot_id": str(solution.snapshot_id),
                    "risk_level": solution.risk_level,
                    "requires_human_confirmation": (
                        context.design.requires_human_confirmation
                        if context.design is not None
                        else None
                    ),
                },
            )
        except Exception as exc:
            await self._fail(
                context.task_ref, stage=STAGE_SOLUTION_APPROVAL, exc=exc, actor=context.actor
            )
            raise

        context.approval = approval
        return self._result(context)

    async def resume_prepare(self, *, task_ref: str, actor_id: str | None = None) -> LoopContext:
        """断点续跑的准备步骤：任务须已由人工恢复到 analyzing。

        重新同步并重建快照（基线可能已变化），绑定新快照但不改变任务状态。
        """
        task = await self._deps.tasks.get(task_ref)
        if task.status != TaskStatus.ANALYZING.value:
            raise StateConflictError(
                "只有 analyzing 状态的任务可以续跑（需先由人工从 blocked 恢复）",
                details={"task_no": task.task_no, "status": task.status},
            )
        if task.project_key is None:
            raise InvalidArgumentError(
                "任务未关联项目，无法加载上下文", details={"task_no": task.task_no}
            )
        project = await self._deps.projects.get(project_key=task.project_key)
        if project is None:
            raise NotFoundError("项目不存在", details={"project_key": task.project_key})

        context = LoopContext(
            task_ref=task.task_no,
            actor=actor_id or "orchestrator",
            task=task,
            project=project,
            rules=build_path_rules(project.context_config),
        )
        try:
            snapshot, _sync = await self._prepare_context(context)
        except Exception as exc:
            await self._fail(
                task.task_no, stage=STAGE_CONTEXT_LOADING, exc=exc, actor=context.actor
            )
            raise

        context.snapshot = snapshot
        context.task = await self._deps.tasks.bind_snapshot(
            task.task_no,
            snapshot_id=snapshot_uuid(snapshot.snapshot_id),
            expected_version=task.version,
        )
        return context

    async def resume(self, *, task_ref: str, actor_id: str | None = None) -> AnalysisLoopResult:
        """断点续跑：重新加载上下文后重跑分析、校验、方案设计与审批闸门。"""
        context = await self.resume_prepare(task_ref=task_ref, actor_id=actor_id)
        await self.analyze(context)
        result = await self.finalize(context)
        if result.task.status != TaskStatus.DESIGNING.value:
            return result
        await self.design(context)
        return await self.request_approval(context)

    async def _prepare_context(self, context: LoopContext) -> tuple[ContextSnapshot, SyncResult]:
        """同步仓库、增量索引、生成并保存快照；不做状态转移。"""
        project = context.project
        git = self._deps.git_factory(project)
        context.git = git
        await git.sync()
        commit = await git.resolve_commit(project.default_branch)
        sync = await self._deps.indexer_factory(project).build(
            project_id=project.id,
            branch=project.default_branch,
            commit=commit,
            rules=context.rules,
        )
        snapshot = await build_snapshot(
            git=git,
            store=self._deps.store,
            project_id=project.id,
            branch=project.default_branch,
            commit=commit,
            tool_versions={"git": await git.version()},
        )
        await self._deps.snapshots.save(
            task_id=context.task.id,
            task_version=context.task.current_version,
            stage=STAGE_ANALYZING,
            snapshot=snapshot,
            payload={"config_version": project.config_version},
        )
        return snapshot, sync

    # ------------------------------------------------------------------ 各步骤内部工具
    async def _call_tool(
        self, context: LoopContext, *, tool: str, agent: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """所有工具调用都经网关；网关拒绝即视为闭环步骤失败。"""
        response = await self._deps.gateway.call(
            ToolRequest(
                tool=tool,
                task_id=str(context.task.id),
                project_id=context.project.project_key,
                agent_run_id=context.tool_run_id,
                agent=agent,
                snapshot_id=self._require_snapshot(context).snapshot_id,
                arguments=arguments,
            )
        )
        context.tool_calls += 1
        if not response.success:
            error = response.error or {}
            if error.get("code") == SNAPSHOT_MISMATCH:
                raise SnapshotInvalidatedError("分析期间基线或配置已变化，请重新分析")
            message = f"工具调用失败：{tool}"
            if (error.get("details") or {}).get("reason") == "ripgrep_missing":
                message = "找不到 ripgrep，请联系管理员安装 rg 或配置 EDA_RIPGREP_BIN 后重启 Worker"
            raise LoopStepError(
                message,
                details={
                    "tool": tool,
                    "agent": agent,
                    "code": error.get("code"),
                    "message": error.get("message"),
                },
            )
        return response.result or {}

    @staticmethod
    def _collect(evidence: dict[str, Evidence], result: Mapping[str, Any]) -> None:
        for item in result.get("matches", []) or []:
            if isinstance(item, dict):
                parsed = Evidence.model_validate(item)
                evidence.setdefault(parsed.evidence_id, parsed)

    @staticmethod
    def _collect_commits(evidence: dict[str, Evidence], result: Mapping[str, Any]) -> None:
        for commit in result.get("commits", []) or []:
            if not isinstance(commit, dict):
                continue
            sha = str(commit.get("sha") or "")
            if not sha:
                continue
            evidence_id = make_evidence_id("git_commit", sha)
            evidence.setdefault(
                evidence_id,
                Evidence(
                    evidence_id=evidence_id,
                    type="git_commit",
                    commit=sha,
                    note=f"{commit.get('subject', '')}（{commit.get('author', '')}）",
                ),
            )

    @staticmethod
    def _base_payload(
        *, task: TaskInfo, project: ProjectInfo, snapshot: ContextSnapshot
    ) -> dict[str, Any]:
        return {
            "task": {
                "task_no": task.task_no,
                "title": task.title,
                "description": task.description,
                "raw_input": task.raw_input,
                "priority": task.priority,
            },
            "project": {
                "project_id": project.project_key,
                "name": project.name,
                "default_branch": project.default_branch,
                "tech_stack": project.tech_stack,
            },
            "snapshot": {
                "snapshot_id": snapshot.snapshot_id,
                "branch": snapshot.branch,
                "commit": snapshot.commit,
                "index_versions": snapshot.index_versions,
            },
        }

    @staticmethod
    def _evidence_payload(evidence: Mapping[str, Evidence]) -> list[dict[str, Any]]:
        return [
            {
                "evidence_id": item.evidence_id,
                "type": item.type,
                "path": item.path,
                "line_start": item.line_start,
                "line_end": item.line_end,
                "commit": item.commit,
                "snippet_hash": item.snippet_hash,
                "symbol": item.symbol,
                "source": item.source,
                "note": item.note,
                "snippet": (item.snippet or "")[:MAX_SNIPPET_CHARS],
            }
            for item in sorted(evidence.values(), key=lambda value: value.evidence_id)
        ]

    @staticmethod
    def _build_payload(
        *,
        task: TaskInfo,
        project: ProjectInfo,
        snapshot: ContextSnapshot,
        evidence: Mapping[str, Evidence],
        project_info: Mapping[str, Any],
        commits: Any,
    ) -> dict[str, Any]:
        return {
            **AnalysisLoop._base_payload(task=task, project=project, snapshot=snapshot),
            "project_info": dict(project_info),
            "evidence": AnalysisLoop._evidence_payload(evidence),
            "recent_commits": commits,
            "instructions": (
                "只能引用 evidence 中的 evidence_id；无证据支撑的结论写入 inferences 并给出 verification。"
            ),
        }

    @staticmethod
    def _build_design_payload(
        *,
        task: TaskInfo,
        project: ProjectInfo,
        snapshot: ContextSnapshot,
        output: AnalysisOutput,
        evidence: Mapping[str, Evidence],
    ) -> dict[str, Any]:
        return {
            **AnalysisLoop._base_payload(task=task, project=project, snapshot=snapshot),
            "analysis": output.model_dump(mode="json"),
            "evidence": AnalysisLoop._evidence_payload(evidence),
            "instructions": (
                "只能引用 evidence 中的 evidence_id；修改范围必须可枚举，"
                "并给出影响范围、风险、回滚方式与测试策略。"
            ),
        }

    @staticmethod
    def _require_snapshot(context: LoopContext) -> ContextSnapshot:
        if context.snapshot is None:
            raise LoopStepError("上下文快照尚未生成", details={"task": context.task_ref})
        return context.snapshot

    @staticmethod
    def _require_git(context: LoopContext) -> GitProvider:
        if context.git is None:
            raise LoopStepError("Git 提供者尚未初始化", details={"task": context.task_ref})
        return context.git

    @staticmethod
    def _result(context: LoopContext) -> AnalysisLoopResult:
        snapshot = AnalysisLoop._require_snapshot(context)
        return AnalysisLoopResult(
            task=context.task,
            snapshot=snapshot,
            evidence=dict(context.evidence),
            tool_calls=context.tool_calls,
            output=context.output,
            verification=context.verification,
            report=context.report,
            token_usage=dict(context.token_usage),
            agent_run_id=context.agent_run_id,
            solution=context.solution,
            approval=context.approval,
        )

    async def _fail(self, task_ref: str, *, stage: str, exc: Exception, actor: str) -> None:
        """把任务推进到 failed 并记录阶段与错误码；转移本身失败时只记日志。"""
        if isinstance(exc, AppError):
            code, message = exc.code, exc.message
        else:
            code, message = "INTERNAL_ERROR", "任务执行异常，请联系管理员检查 Worker 日志"
        logger.error("analysis_loop_failed", stage=stage, task=task_ref, error=code)
        invalidated = isinstance(exc, SnapshotInvalidatedError)
        payload: dict[str, Any] = {"stage": stage, "error_code": code, "error": message}
        if invalidated:
            payload["reason"] = "snapshot_changed"
            payload["open_questions"] = ["基线或配置已变化，请确认后重新分析"]
        try:
            await self._deps.tasks.transition(
                task_ref,
                TaskStatus.BLOCKED if invalidated else TaskStatus.FAILED,
                actor_type="system",
                actor_id=actor,
                payload=payload,
            )
        except AppError:
            logger.warning("analysis_loop_fail_transition_skipped", stage=stage, task=task_ref)
