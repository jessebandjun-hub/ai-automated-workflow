"""证据校验器（P2-9，docs/02 第 2 节）。

Agent 输出引用的每条证据都必须满足：存在于本次检索结果、Commit 与快照一致、
路径未越权且属于快照范围、片段正文确实出现在只读基线中（防编造与防篡改）。
任一项不满足即视为证据校验未通过，任务不得进入方案阶段。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from packages.schemas.agent import AgentOutputBase
from packages.schemas.evidence import Evidence, compute_snippet_hash
from services.context.document_loader import DocumentLoader
from services.context.git_provider import GitProvider
from services.context.snapshot import ContextSnapshot
from services.project.ignore_rules import PathRules

REASON_UNKNOWN_REFERENCE = "unknown_reference"
REASON_COMMIT_MISMATCH = "commit_mismatch"
REASON_COMMIT_NOT_IN_SNAPSHOT = "commit_not_in_snapshot"
REASON_PATH_OUT_OF_SCOPE = "path_out_of_scope"
REASON_DOCUMENT_NOT_IN_SNAPSHOT = "document_not_in_snapshot"
REASON_UNREADABLE = "unreadable"
REASON_LINE_RANGE_INVALID = "line_range_invalid"
REASON_SNIPPET_HASH_MISMATCH = "snippet_hash_mismatch"
REASON_SNIPPET_NOT_IN_BASELINE = "snippet_not_in_baseline"


@dataclass(frozen=True)
class EvidenceIssue:
    evidence_id: str
    reason: str
    detail: str


@dataclass(frozen=True)
class EvidenceReport:
    """校验结果：checked 为校验的证据条数，referenced 为输出引用的去重条数。"""

    checked: int
    referenced: int
    issues: tuple[EvidenceIssue, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.issues


def _normalize(text: str) -> str:
    """与片段哈希一致的归一化：逐行去除行尾空白。"""
    return "\n".join(line.rstrip() for line in text.splitlines())


def _referenced_ids(outputs: Sequence[AgentOutputBase]) -> set[str]:
    return {ref for output in outputs for fact in output.facts for ref in fact.evidence_refs}


async def verify_evidence(
    *,
    snapshot: ContextSnapshot,
    root: Path,
    rules: PathRules,
    evidence: Mapping[str, Evidence],
    outputs: Sequence[AgentOutputBase],
    loader: DocumentLoader | None = None,
    git: GitProvider | None = None,
) -> EvidenceReport:
    """校验证据完整性与输出引用；返回全部问题，不提前中断。"""
    reader = loader or DocumentLoader()
    issues: list[EvidenceIssue] = []
    referenced = _referenced_ids(outputs)

    for evidence_id in sorted(referenced):
        if evidence_id not in evidence:
            issues.append(
                EvidenceIssue(evidence_id, REASON_UNKNOWN_REFERENCE, "输出引用了不存在的证据")
            )

    snapshot_documents = {document.path for document in snapshot.documents}
    for evidence_id in sorted(evidence):
        issues.extend(
            await _verify_item(
                evidence[evidence_id],
                snapshot=snapshot,
                root=root,
                rules=rules,
                reader=reader,
                git=git,
                snapshot_documents=snapshot_documents,
            )
        )

    return EvidenceReport(checked=len(evidence), referenced=len(referenced), issues=tuple(issues))


async def _verify_item(
    item: Evidence,
    *,
    snapshot: ContextSnapshot,
    root: Path,
    rules: PathRules,
    reader: DocumentLoader,
    git: GitProvider | None,
    snapshot_documents: set[str],
) -> list[EvidenceIssue]:
    issues: list[EvidenceIssue] = []

    if item.type == "git_commit":
        # 提交证据不要求等于快照 Commit，但必须位于快照历史内
        if not item.commit:
            issues.append(
                EvidenceIssue(item.evidence_id, REASON_COMMIT_MISMATCH, "提交证据缺少 Commit")
            )
        elif git is not None and not (
            await git.commit_exists(item.commit)
            and await git.is_ancestor(item.commit, snapshot.commit)
        ):
            issues.append(
                EvidenceIssue(
                    item.evidence_id,
                    REASON_COMMIT_NOT_IN_SNAPSHOT,
                    f"Commit {item.commit} 不在快照历史内",
                )
            )
        return issues

    if item.commit != snapshot.commit:
        issues.append(
            EvidenceIssue(
                item.evidence_id,
                REASON_COMMIT_MISMATCH,
                f"证据 Commit {item.commit} 与快照 {snapshot.commit} 不一致",
            )
        )

    if item.path is None:
        return issues
    if rules.is_sensitive(item.path) or rules.is_ignored(item.path):
        issues.append(
            EvidenceIssue(
                item.evidence_id, REASON_PATH_OUT_OF_SCOPE, f"路径 {item.path} 超出授权范围"
            )
        )
        return issues
    if item.type == "document" and item.path not in snapshot_documents:
        issues.append(
            EvidenceIssue(
                item.evidence_id,
                REASON_DOCUMENT_NOT_IN_SNAPSHOT,
                f"文档 {item.path} 不在快照内",
            )
        )
        return issues

    if item.snippet is None:
        return issues
    if item.snippet_hash is not None and compute_snippet_hash(item.snippet) != item.snippet_hash:
        issues.append(
            EvidenceIssue(
                item.evidence_id, REASON_SNIPPET_HASH_MISMATCH, "片段哈希与片段正文不一致"
            )
        )

    text = reader.read_text(root, item.path)
    if text is None:
        issues.append(
            EvidenceIssue(item.evidence_id, REASON_UNREADABLE, f"基线中无法读取 {item.path}")
        )
        return issues

    lines = text.splitlines()
    if item.line_start is not None:
        end = item.line_end if item.line_end is not None else item.line_start
        if item.line_start < 1 or item.line_start > end or end > len(lines):
            issues.append(
                EvidenceIssue(
                    item.evidence_id,
                    REASON_LINE_RANGE_INVALID,
                    f"行号范围 {item.line_start}-{end} 超出文件共 {len(lines)} 行",
                )
            )
            return issues

    if _normalize(item.snippet) not in _normalize(text):
        issues.append(
            EvidenceIssue(
                item.evidence_id, REASON_SNIPPET_NOT_IN_BASELINE, "片段正文未出现在基线文件中"
            )
        )
    return issues
