"""MVP 闭环验证脚本：跑通分析闭环并输出可核对的验证清单。

用法：uv run python scripts/mvp_loop_demo.py

依赖：git、ripgrep。不需要 PostgreSQL、Qdrant 与模型密钥
（持久化走内存实现，模型走脚本化提供方）。
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

from mvp_harness import MvpHarness, ScriptedAnalysisProvider, append_commit, build_harness

from packages.permissions import PlatformRole, ProjectRole
from packages.schemas.agent import Fact
from packages.schemas.evidence import compute_snippet_hash
from services.agents.analysis import AnalysisOutput
from services.agents.evidence import (
    REASON_SNIPPET_HASH_MISMATCH,
    REASON_SNIPPET_NOT_IN_BASELINE,
    REASON_UNKNOWN_REFERENCE,
    verify_evidence,
)
from services.approval import ApprovalAction, ApproverIdentity
from services.context.snapshot import REASON_COMMIT_CHANGED, verify_snapshot
from services.project.ignore_rules import build_path_rules
from services.tool_gateway.errors import (
    PATH_NOT_AUTHORIZED,
    SNAPSHOT_MISMATCH,
    TOOL_NOT_ALLOWED,
)
from services.tool_gateway.registry import ToolRequest

TASK_TITLE = "handler 超时问题"
TASK_DESCRIPTION = "线上反馈 handler 偶发超时，需要定位根因"
APPROVER = ApproverIdentity(
    external_id="user-002",
    name="李四",
    platform_role=PlatformRole.DEVELOPER,
    project_roles=frozenset({ProjectRole.APPROVER}),
)


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


async def create_task(harness: MvpHarness, *, title: str = TASK_TITLE) -> str:
    task = await harness.tasks.create(
        project_key=harness.project.project_key,
        title=title,
        description=TASK_DESCRIPTION,
        raw_input=f"{title}：{TASK_DESCRIPTION}",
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
) -> dict[str, Any]:
    response = await harness.gateway.call(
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
    return {"success": response.success, "error": response.error or {}, "result": response.result}


async def main() -> int:
    checks: list[bool] = []
    with tempfile.TemporaryDirectory(prefix="eda-mvp-") as tmp:
        root = Path(tmp)

        # ---------------------------------------------------------- 主路径
        print("=" * 72)
        print("1. 闭环主路径：任务 → 上下文 → 证据 → 分析 → 校验 → 报告 → 方案 → 审批闸门")
        print("=" * 72)
        harness = build_harness(root / "happy")
        task_no = await create_task(harness)
        result = await harness.loop.run(task_ref=task_no)
        events = await harness.tasks.list_events(task_no)
        trail = [event.to_status for event in events]

        print(f"任务号：{task_no}")
        print(f"状态轨迹：{' → '.join(str(status) for status in trail)}")
        print(f"快照：{result.snapshot.snapshot_id} @ {result.snapshot.commit[:12]}")
        print(f"索引版本：{result.snapshot.index_versions}")
        print(f"工具调用：{result.tool_calls} 次，证据 {len(result.evidence)} 条")
        print(f"token 用量：{result.token_usage}")
        if result.solution is not None:
            print(f"方案版本：v{result.solution.version}（风险等级 {result.solution.risk_level}）")
        if result.approval is not None:
            print(f"审批单：{result.approval.id}（{result.approval.decision}）")
        print()
        print("证据清单：")
        for evidence_id in sorted(result.evidence):
            item = result.evidence[evidence_id]
            location = item.path or "-"
            if item.line_start is not None:
                location = f"{location}:{item.line_start}-{item.line_end}"
            print(
                f"  [{evidence_id}] {item.type} {location} "
                f"commit={(item.commit or '-')[:12]} "
                f"hash={(item.snippet_hash or '-')[:19]} source={item.source or '-'}"
            )
        print()
        print("报告：")
        print(result.report or "(无)")
        print()

        checks.append(
            check(
                "状态轨迹符合状态机",
                trail
                == [
                    "created",
                    "context_loading",
                    "analyzing",
                    "designing",
                    "pending_solution_approval",
                ],
                " → ".join(str(status) for status in trail),
            )
        )
        non_commit = [item for item in result.evidence.values() if item.type != "git_commit"]
        checks.append(
            check(
                "证据带 Commit 与片段哈希且哈希自洽",
                bool(non_commit)
                and all(
                    item.commit == result.snapshot.commit
                    and item.snippet_hash
                    and item.snippet is not None
                    and compute_snippet_hash(item.snippet) == item.snippet_hash
                    for item in non_commit
                ),
                f"{len(non_commit)} 条代码/文档证据",
            )
        )
        checks.append(
            check(
                "代码与文档两路证据都命中",
                any(item.type == "code" for item in non_commit)
                and any(item.type == "document" for item in non_commit),
                f"code={sum(1 for i in non_commit if i.type == 'code')} "
                f"document={sum(1 for i in non_commit if i.type == 'document')}",
            )
        )
        verification = result.verification
        checks.append(
            check(
                "证据校验通过",
                verification is not None
                and verification.ok
                and verification.checked == len(result.evidence)
                and verification.referenced >= 1,
                f"checked={verification.checked if verification else 0} "
                f"referenced={verification.referenced if verification else 0}",
            )
        )
        report = result.report or ""
        referenced = {
            reference
            for fact in (result.output.facts if result.output else [])
            for reference in fact.evidence_refs
        }
        checks.append(
            check(
                "报告可回溯（引用证据 ID 与快照 Commit）",
                bool(report)
                and all(reference in report for reference in referenced)
                and result.snapshot.commit in report,
                f"引用 {len(referenced)} 条",
            )
        )
        allow_records = [record for record in harness.audit.records if record.decision == "allow"]
        checks.append(
            check(
                "工具调用全部审计（allow）",
                len(allow_records) == result.tool_calls
                and len(harness.audit.records) == result.tool_calls,
                f"审计 {len(harness.audit.records)} 条",
            )
        )
        checks.append(
            check(
                "Agent Run 落库且用量累计到任务",
                len(harness.runs.records) == 2
                and all(record.status == "succeeded" for record in harness.runs.records)
                and result.task.token_used == int(result.token_usage.get("total", 0))
                and result.task.token_used > 0
                and result.task.cost_amount > 0,
                f"runs={len(harness.runs.records)} token_used={result.task.token_used} "
                f"cost={result.task.cost_amount}",
            )
        )

        # ---------------------------------------------------------- 网关拒绝
        print("=" * 72)
        print("2. 工具网关：越权路径 / 敏感文件 / 未授权工具")
        print("=" * 72)
        snapshot_id = result.snapshot.snapshot_id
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
        checks.append(
            check(
                "越权路径被拒绝",
                not outside["success"] and outside["error"].get("code") == PATH_NOT_AUTHORIZED,
                str(outside["error"].get("code")),
            )
        )
        checks.append(
            check(
                "敏感文件被拒绝",
                not sensitive["success"] and sensitive["error"].get("code") == PATH_NOT_AUTHORIZED,
                str(sensitive["error"].get("code")),
            )
        )
        checks.append(
            check(
                "未授权工具被拒绝",
                not unauthorized["success"]
                and unauthorized["error"].get("code") == TOOL_NOT_ALLOWED,
                str(unauthorized["error"].get("code")),
            )
        )
        deny_records = [record for record in harness.audit.records if record.decision == "deny"]
        checks.append(
            check(
                "拒绝同样写审计",
                len(deny_records) == 3,
                f"deny {len(deny_records)} 条",
            )
        )

        # ---------------------------------------------------------- 快照失效
        print("=" * 72)
        print("3. 快照失效：基线 Commit 变化")
        print("=" * 72)
        append_commit(
            harness.origin,
            relative="src/app.py",
            content="def handler(event):\n    return event\n\n\ndef handler_v2(event):\n    return event\n",
            message="feat: 新增 handler_v2",
        )
        await harness.git.sync()
        validation = await verify_snapshot(result.snapshot, git=harness.git)
        stale = await call_tool(
            harness,
            tool="code_search",
            agent="analysis",
            snapshot_id=snapshot_id,
            arguments={"keyword": "handler"},
        )
        checks.append(
            check(
                "基线 Commit 变化后快照失效",
                not validation.valid and validation.reason == REASON_COMMIT_CHANGED,
                f"reason={validation.reason} current={str(validation.details.get('current_commit'))[:12]}",
            )
        )
        checks.append(
            check(
                "失效快照的工具调用被拒绝",
                not stale["success"] and stale["error"].get("code") == SNAPSHOT_MISMATCH,
                str(stale["error"].get("code")),
            )
        )

        # ---------------------------------------------------------- 证据校验负向
        print("=" * 72)
        print("4. 证据校验负向：编造引用 / 篡改片段 / 哈希不符")
        print("=" * 72)
        rules = build_path_rules(harness.project.context_config)
        baseline = await harness.git.materialize(result.snapshot.commit)
        sample = next(item for item in non_commit if item.snippet)
        tampered = sample.model_copy(update={"snippet": f"{sample.snippet}\n# 伪造内容"})
        rehashed = sample.model_copy(
            update={"snippet_hash": compute_snippet_hash(f"{sample.snippet}#")}
        )
        forged_output = AnalysisOutput(
            agent="analysis",
            task_id=task_no,
            snapshot_id=snapshot_id,
            summary="编造引用",
            facts=[Fact(statement="编造", evidence_refs=["ev_not_exist"])],
            inferences=[],
            open_questions=[],
            confidence=0.9,
            root_cause="未知",
        )
        negative = await verify_evidence(
            snapshot=result.snapshot,
            root=baseline,
            rules=rules,
            evidence={
                **result.evidence,
                tampered.evidence_id + "_tampered": tampered,
                rehashed.evidence_id + "_rehashed": rehashed,
            },
            outputs=[forged_output],
            git=harness.git,
        )
        reasons = {issue.reason for issue in negative.issues}
        checks.append(
            check(
                "编造引用被识别",
                REASON_UNKNOWN_REFERENCE in reasons,
                f"issues={sorted(reasons)}",
            )
        )
        checks.append(
            check(
                "篡改片段被识别",
                REASON_SNIPPET_NOT_IN_BASELINE in reasons,
                "片段正文未出现在基线",
            )
        )
        checks.append(
            check(
                "哈希与正文不符被识别",
                REASON_SNIPPET_HASH_MISMATCH in reasons,
                "片段哈希与正文不一致",
            )
        )

        # ---------------------------------------------------------- 失败与降级路径
        print("=" * 72)
        print("5. 失败与降级：证据校验失败 → failed；置信度不足 → blocked")
        print("=" * 72)
        forged = build_harness(
            root / "forged", provider=ScriptedAnalysisProvider(unknown_reference=True)
        )
        forged_no = await create_task(forged)
        forged_result = await forged.loop.run(task_ref=forged_no)
        forged_events = await forged.tasks.list_events(forged_no)
        checks.append(
            check(
                "引用不存在证据时任务转 failed",
                forged_result.task.status == "failed"
                and forged_result.verification is not None
                and not forged_result.verification.ok
                and forged_events[-1].payload.get("stage") == "evidence_verification",
                f"status={forged_result.task.status}",
            )
        )

        cautious = build_harness(
            root / "cautious", provider=ScriptedAnalysisProvider(confidence=0.4)
        )
        cautious_no = await create_task(cautious)
        cautious_result = await cautious.loop.run(task_ref=cautious_no)
        checks.append(
            check(
                "置信度低于阈值时任务转 blocked 等待人工",
                cautious_result.task.status == "blocked"
                and cautious_result.report is not None
                and cautious_result.verification is not None
                and cautious_result.verification.ok,
                f"status={cautious_result.task.status} "
                f"confidence={cautious_result.output.confidence if cautious_result.output else None}",
            )
        )

        # ---------------------------------------------------------- 方案审批闸门
        print("=" * 72)
        print("6. 方案审批闸门：审批单已创建 → approve / reject")
        print("=" * 72)
        approval = result.approval
        solution = result.solution
        checks.append(
            check(
                "审批单已创建并绑定方案版本与快照",
                approval is not None
                and solution is not None
                and approval.decision == "pending"
                and approval.solution_version == solution.version
                and approval.snapshot_id == solution.snapshot_id
                and len(await harness.approvals.list_for_task(result.task.id)) == 1,
                f"approval={approval.id if approval else None} "
                f"solution_version={approval.solution_version if approval else None}",
            )
        )

        if approval is not None:
            decided = await harness.approval_service.decide(
                str(approval.id),
                action=ApprovalAction.APPROVE,
                approver=APPROVER,
                comment="方案可行",
            )
            approved_task = await harness.tasks.get(task_no)
            checks.append(
                check(
                    "approve 后任务为 approved",
                    decided.decision == "approved" and approved_task.status == "approved",
                    f"status={approved_task.status}",
                )
            )

        reject_harness = build_harness(root / "reject")
        reject_no = await create_task(reject_harness)
        reject_result = await reject_harness.loop.run(task_ref=reject_no)
        reject_approval = reject_result.approval
        if reject_approval is not None:
            rejected = await reject_harness.approval_service.decide(
                str(reject_approval.id),
                action=ApprovalAction.REJECT,
                approver=APPROVER,
                comment="修改范围过大",
            )
            reject_task = await reject_harness.tasks.get(reject_no)
            checks.append(
                check(
                    "reject 后任务回到 designing",
                    rejected.decision == "rejected" and reject_task.status == "designing",
                    f"status={reject_task.status}",
                )
            )

    print("=" * 72)
    passed = sum(1 for item in checks if item)
    print(f"验证结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
