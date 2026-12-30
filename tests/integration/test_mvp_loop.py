"""MVP 闭环集成验证：真实临时 Git 仓库 + 真实 ripgrep + 内存持久化 + 脚本化模型。

不依赖 Docker、PostgreSQL、Qdrant 与模型密钥；持久化与模型提供方走内存/脚本化实现，
编排、工具网关、证据校验与报告渲染均为生产代码。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mvp_harness import (  # noqa: E402
    MvpHarness,
    ScriptedAnalysisProvider,
    append_commit,
    build_harness,
)

from packages.common.errors import (  # noqa: E402
    PermissionDeniedError,
    StateConflictError,
    UpstreamError,
)
from packages.permissions import PlatformRole, ProjectRole  # noqa: E402
from packages.schemas.agent import Fact  # noqa: E402
from packages.schemas.evidence import compute_snippet_hash  # noqa: E402
from services.agents.analysis import AnalysisOutput  # noqa: E402
from services.agents.evidence import (  # noqa: E402
    REASON_SNIPPET_HASH_MISMATCH,
    REASON_SNIPPET_NOT_IN_BASELINE,
    REASON_UNKNOWN_REFERENCE,
    verify_evidence,
)
from services.approval import ApprovalAction, ApproverIdentity  # noqa: E402
from services.context.snapshot import REASON_COMMIT_CHANGED, verify_snapshot  # noqa: E402
from services.model_gateway.errors import ModelUnavailableError  # noqa: E402
from services.model_gateway.providers import ProviderResult  # noqa: E402
from services.orchestrator.graph import AnalysisGraph  # noqa: E402
from services.project.ignore_rules import build_path_rules  # noqa: E402
from services.task.state_machine import TaskStatus  # noqa: E402
from services.tool_gateway.errors import (  # noqa: E402
    PATH_NOT_AUTHORIZED,
    SNAPSHOT_MISMATCH,
    TOOL_NOT_ALLOWED,
)
from services.tool_gateway.registry import ToolRequest, ToolResponse  # noqa: E402


@pytest.fixture
def harness(tmp_path: Path) -> MvpHarness:
    return build_harness(tmp_path / "workspace")


async def create_task(harness: MvpHarness) -> str:
    task = await harness.tasks.create(
        project_key=harness.project.project_key,
        title="handler 超时问题",
        description="线上反馈 handler 偶发超时，需要定位根因",
        raw_input="handler 超时问题：线上反馈 handler 偶发超时",
        task_type="analysis",
        priority="normal",
        source_channel="api",
        source_event_id=None,
        constraints=["保持现有接口兼容"],
        creator_external_id="user-001",
        creator_name="张三",
        creator_role="developer",
    )
    return task.task_no


async def call_tool(
    harness: MvpHarness,
    *,
    tool: str,
    agent: str,
    snapshot_id: str | None,
    arguments: dict[str, Any],
) -> ToolResponse:
    return await harness.gateway.call(
        ToolRequest(
            tool=tool,
            task_id="TASK-1001",
            project_id=harness.project.project_key,
            agent_run_id="run-manual",
            agent=agent,
            snapshot_id=snapshot_id,
            arguments=arguments,
        )
    )


def approver() -> ApproverIdentity:
    return ApproverIdentity(
        external_id="user-002",
        name="李四",
        platform_role=PlatformRole.DEVELOPER,
        project_roles=frozenset({ProjectRole.APPROVER}),
    )


async def test_analysis_loop_reaches_pending_solution_approval(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    events = await harness.tasks.list_events(task_no)

    assert [event.to_status for event in events] == [
        "created",
        "context_loading",
        "analyzing",
        "designing",
        "pending_solution_approval",
    ]
    assert result.task.status == "pending_solution_approval"
    assert result.verification is not None
    assert result.verification.ok
    assert result.verification.checked == len(result.evidence)

    non_commit = [item for item in result.evidence.values() if item.type != "git_commit"]
    assert {item.type for item in non_commit} >= {"code", "document"}
    for item in non_commit:
        assert item.commit == result.snapshot.commit
        assert item.snippet is not None
        assert item.snippet_hash is not None
        assert compute_snippet_hash(item.snippet) == item.snippet_hash

    assert result.output is not None
    referenced = {ref for fact in result.output.facts for ref in fact.evidence_refs}
    assert referenced
    assert referenced <= set(result.evidence)
    assert result.report is not None
    assert result.snapshot.commit in result.report
    assert all(reference in result.report for reference in referenced)

    assert len(harness.audit.records) == result.tool_calls
    assert all(record.decision == "allow" for record in harness.audit.records)
    assert [record.agent_type for record in harness.runs.records] == ["analysis", "architect"]
    assert all(record.status == "succeeded" for record in harness.runs.records)
    assert result.task.token_used == int(result.token_usage["total"])
    assert result.task.cost_amount > 0


async def test_gateway_denies_out_of_scope_paths_and_unauthorized_tool(
    harness: MvpHarness,
) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    snapshot_id = result.snapshot.snapshot_id
    audited = len(harness.audit.records)

    outside = await call_tool(
        harness,
        tool="code_search",
        agent="analysis",
        snapshot_id=snapshot_id,
        arguments={"keyword": "handler", "paths": ["../etc/passwd"]},
    )
    sensitive = await call_tool(
        harness,
        tool="code_search",
        agent="analysis",
        snapshot_id=snapshot_id,
        arguments={"keyword": "handler", "paths": ["secrets/token.txt"]},
    )
    unauthorized = await call_tool(
        harness,
        tool="code_search",
        agent="project",
        snapshot_id=snapshot_id,
        arguments={"keyword": "handler"},
    )

    for response, code in (
        (outside, PATH_NOT_AUTHORIZED),
        (sensitive, PATH_NOT_AUTHORIZED),
        (unauthorized, TOOL_NOT_ALLOWED),
    ):
        assert not response.success
        assert response.error is not None
        assert response.error["code"] == code

    denied = [record for record in harness.audit.records[audited:] if record.decision == "deny"]
    assert len(denied) == 3


async def test_snapshot_invalidated_after_baseline_commit_changes(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)

    append_commit(
        harness.origin,
        relative="src/app.py",
        content="def handler(event):\n    return event\n",
        message="feat: 调整 handler",
    )
    await harness.git.sync()

    validation = await verify_snapshot(result.snapshot, git=harness.git)
    assert not validation.valid
    assert validation.reason == REASON_COMMIT_CHANGED

    stale = await call_tool(
        harness,
        tool="code_search",
        agent="analysis",
        snapshot_id=result.snapshot.snapshot_id,
        arguments={"keyword": "handler"},
    )
    assert not stale.success
    assert stale.error is not None
    assert stale.error["code"] == SNAPSHOT_MISMATCH


async def test_evidence_verifier_detects_forged_and_tampered_evidence(
    harness: MvpHarness,
) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)

    rules = build_path_rules(harness.project.context_config)
    baseline = await harness.git.materialize(result.snapshot.commit)
    sample = next(item for item in result.evidence.values() if item.type == "code" and item.snippet)
    tampered = sample.model_copy(update={"snippet": f"{sample.snippet}\n# 伪造内容"})
    rehashed = sample.model_copy(update={"snippet_hash": compute_snippet_hash("伪造")})
    forged = AnalysisOutput(
        agent="analysis",
        task_id=task_no,
        snapshot_id=result.snapshot.snapshot_id,
        summary="编造引用",
        facts=[Fact(statement="编造", evidence_refs=["ev_not_exist"])],
        inferences=[],
        open_questions=[],
        confidence=0.9,
        root_cause="未知",
    )

    report = await verify_evidence(
        snapshot=result.snapshot,
        root=baseline,
        rules=rules,
        evidence={**result.evidence, "tampered": tampered, "rehashed": rehashed},
        outputs=[forged],
        git=harness.git,
    )
    reasons = {issue.reason for issue in report.issues}
    assert not report.ok
    assert REASON_UNKNOWN_REFERENCE in reasons
    assert REASON_SNIPPET_NOT_IN_BASELINE in reasons
    assert REASON_SNIPPET_HASH_MISMATCH in reasons


async def test_forged_reference_fails_task_and_low_confidence_blocks(tmp_path: Path) -> None:
    forged = build_harness(
        tmp_path / "forged", provider=ScriptedAnalysisProvider(unknown_reference=True)
    )
    forged_no = await create_task(forged)
    forged_result = await forged.loop.run(task_ref=forged_no)
    forged_events = await forged.tasks.list_events(forged_no)

    assert forged_result.task.status == "failed"
    assert forged_result.verification is not None
    assert not forged_result.verification.ok
    assert forged_events[-1].payload.get("stage") == "evidence_verification"

    cautious = build_harness(
        tmp_path / "cautious", provider=ScriptedAnalysisProvider(confidence=0.4)
    )
    cautious_no = await create_task(cautious)
    cautious_result = await cautious.loop.run(task_ref=cautious_no)

    assert cautious_result.task.status == "blocked"
    assert cautious_result.verification is not None
    assert cautious_result.verification.ok
    assert cautious_result.report is not None


async def test_graph_orchestration_matches_sequential_loop(harness: MvpHarness) -> None:
    """LangGraph 编排与顺序执行产出一致的状态轨迹与结果。"""
    task_no = await create_task(harness)
    graph = AnalysisGraph(harness.loop, checkpointer=MemorySaver())

    result = await graph.run(task_ref=task_no)
    events = await harness.tasks.list_events(task_no)

    assert [event.to_status for event in events] == [
        "created",
        "context_loading",
        "analyzing",
        "designing",
        "pending_solution_approval",
    ]
    assert result.task.status == "pending_solution_approval"
    assert result.verification is not None
    assert result.verification.ok
    assert result.report is not None
    assert result.approval is not None
    assert len(harness.audit.records) == result.tool_calls


async def test_graph_marks_task_failed_and_reraises_model_error(harness: MvpHarness) -> None:
    """模型不可用时任务转 failed（事件记录阶段与错误码），图结束后重新抛出异常。"""
    task_no = await create_task(harness)

    async def _boom(**_kwargs: Any) -> ProviderResult:
        raise UpstreamError("模型不可用")

    harness.provider.complete = _boom  # type: ignore[method-assign]
    graph = AnalysisGraph(harness.loop)

    with pytest.raises(ModelUnavailableError):
        await graph.run(task_ref=task_no)

    task = await harness.tasks.get(task_no)
    events = await harness.tasks.list_events(task_no)
    assert task.status == "failed"
    assert events[-1].to_status == "failed"
    assert events[-1].payload.get("stage") == "analyzing"
    assert events[-1].payload.get("error_code")
    assert harness.runs.records[-1].status == "failed"


async def test_resume_after_blocked_reruns_analysis(harness: MvpHarness) -> None:
    """低置信度转 blocked；人工补充并恢复到 analyzing 后续跑，重新加载上下文并重跑分析。"""
    harness.provider.confidence = 0.4
    task_no = await create_task(harness)
    blocked = await harness.loop.run(task_ref=task_no)
    assert blocked.task.status == "blocked"

    await harness.tasks.transition(
        task_no,
        TaskStatus.ANALYZING,
        actor_type="user",
        actor_id="user-001",
        payload={"supplement": "已补充链路耗时数据"},
    )
    harness.provider.confidence = 0.85
    result = await harness.loop.resume(task_ref=task_no)
    for run in harness.runs.records[-2:]:
        assert run.input["user_input"]["supplements"] == ["已补充链路耗时数据"]
        assert run.input["user_input"]["constraints"] == ["保持现有接口兼容"]

    events = await harness.tasks.list_events(task_no)
    assert [event.to_status for event in events] == [
        "created",
        "context_loading",
        "analyzing",
        "blocked",
        "analyzing",
        "designing",
        "pending_solution_approval",
    ]
    assert result.task.status == "pending_solution_approval"
    assert result.verification is not None
    assert result.verification.ok
    assert result.task.snapshot_id is not None


async def test_resume_requires_analyzing_status(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    with pytest.raises(StateConflictError):
        await harness.loop.resume(task_ref=task_no)


async def test_graph_resume_after_blocked(harness: MvpHarness) -> None:
    harness.provider.confidence = 0.4
    task_no = await create_task(harness)
    graph = AnalysisGraph(harness.loop, checkpointer=MemorySaver())
    first = await graph.run(task_ref=task_no)
    assert first.task.status == "blocked"

    await harness.tasks.transition(
        task_no,
        TaskStatus.ANALYZING,
        actor_type="user",
        actor_id="user-001",
        payload={"supplement": "已补充链路耗时数据"},
    )
    harness.provider.confidence = 0.85
    second = await graph.run(task_ref=task_no, resume=True)

    assert second.task.status == "pending_solution_approval"
    assert second.verification is not None
    assert second.verification.ok
    assert second.report is not None


async def test_solution_approval_gate_creates_pending_approval(harness: MvpHarness) -> None:
    """闭环停在方案审批闸门：方案版本落库，审批单绑定方案版本与快照。"""
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)

    assert result.task.status == "pending_solution_approval"
    assert result.task.solution_version == 1
    assert result.solution is not None
    assert result.solution.version == 1
    assert result.solution.snapshot_id == result.task.snapshot_id
    assert result.solution.content["solution"]["steps"]
    assert result.approval is not None
    assert result.approval.decision == "pending"
    assert result.approval.approval_type == "solution"
    assert result.approval.solution_id == result.solution.id
    assert result.approval.solution_version == result.solution.version
    assert result.approval.snapshot_id == result.solution.snapshot_id

    events = await harness.tasks.list_events(task_no)
    assert events[-1].to_status == "pending_solution_approval"
    assert events[-1].payload.get("approval_id") == str(result.approval.id)


async def test_solution_approval_is_idempotent_per_solution_version(harness: MvpHarness) -> None:
    """同一任务同一方案版本重复创建审批单时返回既有审批单，不产生第二条记录。"""
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    assert result.approval is not None
    assert result.solution is not None

    duplicate = await harness.approval_service.create_solution_approval(
        task_id=result.task.id,
        task_version=result.task.current_version,
        solution_id=result.solution.id,
        solution_version=result.solution.version,
        snapshot_id=result.solution.snapshot_id,
        requester_id="user-001",
    )

    assert duplicate.id == result.approval.id
    assert len(await harness.approvals.list_for_task(result.task.id)) == 1


async def test_approve_moves_task_to_approved(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    assert result.approval is not None

    decided = await harness.approval_service.decide(
        str(result.approval.id),
        action=ApprovalAction.APPROVE,
        approver=approver(),
        comment="方案可行",
    )

    task = await harness.tasks.get(task_no)
    events = await harness.tasks.list_events(task_no)
    assert (await harness.solutions.get(task.id, task.solution_version)).status == "approved"
    assert decided.decision == "approved"
    assert decided.approver_id == "user-002"
    assert decided.comment == "方案可行"
    assert task.status == "approved"
    assert events[-1].to_status == "approved"
    assert events[-1].payload.get("approval_id") == str(result.approval.id)

    # 同一审批单的重复动作只生效一次，返回首次结果且不产生新的状态变更
    again = await harness.approval_service.decide(
        str(result.approval.id), action=ApprovalAction.APPROVE, approver=approver()
    )
    assert again.id == decided.id
    assert len(await harness.tasks.list_events(task_no)) == len(events)


async def test_reject_returns_task_to_designing(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    assert result.approval is not None

    decided = await harness.approval_service.decide(
        str(result.approval.id),
        action=ApprovalAction.REJECT,
        approver=approver(),
        comment="修改范围过大",
    )

    task = await harness.tasks.get(task_no)
    events = await harness.tasks.list_events(task_no)
    assert (await harness.solutions.get(task.id, task.solution_version)).status == "rejected"
    assert decided.decision == "rejected"
    assert task.status == "designing"
    assert events[-1].to_status == "designing"
    assert events[-1].payload.get("decision") == "rejected"


async def test_snapshot_mismatch_blocks_approval(harness: MvpHarness) -> None:
    import uuid

    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    assert result.approval is not None
    await harness.tasks.bind_snapshot(task_no, snapshot_id=uuid.uuid4())
    decision = await harness.approval_service.decide(
        str(result.approval.id), action=ApprovalAction.APPROVE, approver=approver()
    )
    assert decision.decision == "expired"
    assert (await harness.tasks.get(task_no)).status == "blocked"
    assert (await harness.solutions.get(result.task.id, 1)).status == "expired"


async def test_leaving_gate_without_approval_record_is_rejected(harness: MvpHarness) -> None:
    """未经审批记录离开闸门被状态机拒绝（人工取消除外）。"""
    task_no = await create_task(harness)
    await harness.loop.run(task_ref=task_no)

    with pytest.raises(StateConflictError):
        await harness.tasks.transition(
            task_no, TaskStatus.APPROVED, actor_type="user", actor_id="user-002"
        )
    assert (await harness.tasks.get(task_no)).status == "pending_solution_approval"


async def test_decide_requires_project_approver_or_platform_admin(harness: MvpHarness) -> None:
    """审批人来源为项目 approvers + 平台管理员（docs/05 Q-06）；developer 与 maintainer 都无权审批。"""
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    assert result.approval is not None

    for identity in (
        ApproverIdentity(
            external_id="user-003",
            name="王五",
            platform_role=PlatformRole.DEVELOPER,
            project_roles=frozenset({ProjectRole.DEVELOPER}),
        ),
        ApproverIdentity(
            external_id="user-005",
            name="钱七",
            platform_role=PlatformRole.DEVELOPER,
            project_roles=frozenset({ProjectRole.MAINTAINER}),
        ),
    ):
        with pytest.raises(PermissionDeniedError):
            await harness.approval_service.decide(
                str(result.approval.id), action=ApprovalAction.APPROVE, approver=identity
            )
    assert (await harness.tasks.get(task_no)).status == "pending_solution_approval"

    admin = ApproverIdentity(
        external_id="user-004", name="赵六", platform_role=PlatformRole.PLATFORM_ADMIN
    )
    decided = await harness.approval_service.decide(
        str(result.approval.id), action=ApprovalAction.APPROVE, approver=admin
    )
    assert decided.decision == "approved"
    assert (await harness.tasks.get(task_no)).status == "approved"
