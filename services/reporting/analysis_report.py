"""分析报告渲染（P2-11 最小实现，docs/01 第 6 节）。

报告必须可回溯：每条事实都带证据引用，证据清单带路径、行号、Commit 与片段哈希。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from packages.schemas.agent import AgentOutputBase
from packages.schemas.evidence import Evidence
from services.agents.evidence import EvidenceReport
from services.context.snapshot import ContextSnapshot
from services.task.service import TaskInfo


def _evidence_label(item: Evidence | None, evidence_id: str) -> str:
    if item is None:
        return f"[{evidence_id}] 证据缺失"
    location = item.path or "-"
    if item.line_start is not None:
        end = item.line_end if item.line_end is not None else item.line_start
        location = f"{location}:{item.line_start}-{end}"
    commit = (item.commit or "-")[:8]
    digest = (item.snippet_hash or "-")[:19]
    return f"[{evidence_id}] {item.type} {location} @ {commit} {digest}"


def render_analysis_report(
    *,
    task: TaskInfo,
    snapshot: ContextSnapshot,
    output: AgentOutputBase,
    evidence: Mapping[str, Evidence],
    verification: EvidenceReport,
    generated_at: datetime | None = None,
) -> str:
    """渲染 Markdown 报告：任务、快照、结论、事实与证据、推测、待验证问题、校验结果。"""
    moment = generated_at or datetime.now(UTC)
    index_versions = ", ".join(
        f"{name}={version}" for name, version in sorted(snapshot.index_versions.items())
    )
    lines: list[str] = [
        f"# 研发分析报告：{task.title}",
        "",
        "## 任务",
        f"- 任务号：{task.task_no}",
        f"- 项目：{task.project_name or task.project_key or '未关联'}",
        f"- 状态：{task.status}",
        f"- 生成时间：{moment.isoformat()}",
        "",
        "## 上下文快照",
        f"- 快照：{snapshot.snapshot_id}",
        f"- 分支 / Commit：{snapshot.branch} @ {snapshot.commit}",
        f"- 索引版本：{index_versions or '无'}",
        "",
        "## 结论摘要",
        output.summary,
        "",
        "## 事实与证据",
    ]

    if output.facts:
        for fact in output.facts:
            lines.append(f"- {fact.statement}")
            for reference in fact.evidence_refs:
                lines.append(f"  - {_evidence_label(evidence.get(reference), reference)}")
    else:
        lines.append("- （无已确认事实）")

    lines.extend(["", "## 推测"])
    if output.inferences:
        for inference in output.inferences:
            lines.append(f"- {inference.statement}")
            lines.append(f"  - 依据：{inference.basis}")
            lines.append(f"  - 验证方式：{inference.verification}")
    else:
        lines.append("- （无推测）")

    lines.extend(["", "## 待验证问题"])
    if output.open_questions:
        lines.extend(f"- {question}" for question in output.open_questions)
    else:
        lines.append("- （无）")

    lines.extend(["", "## 证据校验"])
    lines.append(f"- 置信度：{output.confidence:.2f}")
    lines.append(f"- 校验证据 {verification.checked} 条，输出引用 {verification.referenced} 条")
    if verification.ok:
        lines.append("- 结论：通过")
    else:
        lines.append("- 结论：未通过")
        for issue in verification.issues:
            lines.append(f"  - [{issue.evidence_id}] {issue.reason}：{issue.detail}")

    lines.extend(["", "## 证据清单"])
    if evidence:
        for evidence_id in sorted(evidence):
            item = evidence[evidence_id]
            lines.append(f"- {_evidence_label(item, evidence_id)}（来源：{item.source or '-'}）")
    else:
        lines.append("- （无证据）")

    return "\n".join(lines) + "\n"
