"""证据结构（docs/02 第 2 节，D-09）。"""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, Field

EvidenceType = Literal["code", "git_commit", "document", "test_output", "config"]
EvidenceSource = Literal["keyword", "vector", "symbol"]


class Evidence(BaseModel):
    """代码/文档证据：路径、行号范围、Commit SHA 与片段哈希。"""

    evidence_id: str
    type: EvidenceType
    path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    commit: str | None = None
    snippet_hash: str | None = None
    symbol: str | None = None
    note: str | None = None
    # 以下为检索增强字段：片段正文、相关性得分与命中来源
    snippet: str | None = None
    score: float | None = None
    source: EvidenceSource | None = None


class EvidenceList(BaseModel):
    items: list[Evidence] = Field(default_factory=list)
    total: int = 0
    truncated: bool = False


def compute_snippet_hash(text: str) -> str:
    """片段哈希：忽略行尾空白，保证同一片段在不同上下文窗口下哈希一致。"""
    normalized = "\n".join(line.rstrip() for line in text.splitlines())
    return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def make_evidence_id(*parts: str) -> str:
    """证据 ID 由定位信息派生，相同位置与内容得到相同 ID，便于去重与引用校验。"""
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"ev_{digest}"
