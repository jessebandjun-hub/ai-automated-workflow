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

from packages.common.errors import StateConflictError, UpstreamError  # noqa: E402
from packages.schemas.agent import Fact  # noqa: E402
from packages.schemas.evidence import compute_snippet_hash  # noqa: E402
from services.agents.analysis import AnalysisOutput  # noqa: E402
from services.agents.evidence import (  # noqa: E402
    REASON_SNIPPET_HASH_MISMATCH,
    REASON_SNIPPET_NOT_IN_BASELINE,
    REASON_UNKNOWN_REFERENCE,
    verify_evidence,
)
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
        constraints=[],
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


async def test_analysis_loop_reaches_designing_with_verified_evidence(harness: MvpHarness) -> None:
    task_no = await create_task(harness)
    result = await harness.loop.run(task_ref=task_no)
    events = await harness.tasks.list_events(task_no)

    assert [event.to_status for event in events] == [
        "created",
        "context_loading",
        "analyzing",
        "designing",
    ]
    assert result.task.status == "designing"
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
    assert len(harness.runs.records) == 1
    assert harness.runs.records[0].status == "succeeded"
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
    ]
    assert result.task.status == "designing"
    assert result.verification is not None
    assert result.verification.ok
    assert result.report is not None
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

    events = await harness.tasks.list_events(task_no)
    assert [event.to_status for event in events] == [
        "created",
        "context_loading",
        "analyzing",
        "blocked",
        "analyzing",
        "designing",
    ]
    assert result.task.status == "designing"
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

    assert second.task.status == "designing"
    assert second.verification is not None
    assert second.verification.ok
    assert second.report is not None
