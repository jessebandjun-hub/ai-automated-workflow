"""切分：文档按标题层级切分，代码按符号定义切分，超长内容二次切分（docs/04 第 6 节）。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from services.context.ast_parser import SymbolDefinition

MAX_CHUNK_CHARS = 1600
CODE_WINDOW_LINES = 60
_ATX_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")

ChunkKind = Literal["code", "document"]


@dataclass(frozen=True)
class Chunk:
    kind: ChunkKind
    path: str
    line_start: int
    line_end: int
    text: str
    chunk_hash: str
    blob_hash: str
    symbol: str | None = None
    heading: str | None = None


def compute_chunk_hash(text: str) -> str:
    normalized = "\n".join(line.rstrip() for line in text.splitlines())
    return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _make_chunk(
    *,
    kind: ChunkKind,
    path: str,
    blob_hash: str,
    lines: Sequence[str],
    start: int,
    end: int,
    symbol: str | None = None,
    heading: str | None = None,
) -> Chunk | None:
    text = "\n".join(lines[start - 1 : end]).strip("\n")
    if not text.strip():
        return None
    return Chunk(
        kind=kind,
        path=path,
        line_start=start,
        line_end=end,
        text=text,
        chunk_hash=compute_chunk_hash(text),
        blob_hash=blob_hash,
        symbol=symbol,
        heading=heading,
    )


def _split_by_paragraphs(
    *,
    kind: ChunkKind,
    path: str,
    blob_hash: str,
    lines: Sequence[str],
    start: int,
    end: int,
    heading: str | None,
    symbol: str | None = None,
) -> list[Chunk]:
    """按空行分段累加，超过上限即切分，保留每段的真实行号范围。"""
    chunks: list[Chunk] = []
    piece_start = start
    size = 0
    for index in range(start, end + 1):
        line = lines[index - 1]
        size += len(line) + 1
        is_boundary = not line.strip() or index == end
        if size >= MAX_CHUNK_CHARS and is_boundary or index == end:
            chunk = _make_chunk(
                kind=kind,
                path=path,
                blob_hash=blob_hash,
                lines=lines,
                start=piece_start,
                end=index,
                symbol=symbol,
                heading=heading,
            )
            if chunk is not None:
                chunks.append(chunk)
            piece_start = index + 1
            size = 0
    return chunks


def chunk_markdown(*, path: str, text: str, blob_hash: str) -> list[Chunk]:
    """Markdown 按标题层级切分，保留章节路径；超长章节二次切分。"""
    lines = text.splitlines()
    if not lines:
        return []

    sections: list[tuple[list[str], int, int]] = []
    stack: list[tuple[int, str]] = []
    heading_path: list[str] = []
    section_start = 1
    for index, line in enumerate(lines, start=1):
        match = _ATX_HEADING.match(line)
        if match is None:
            continue
        if index > section_start:
            sections.append((list(heading_path), section_start, index - 1))
        level = len(match.group(1))
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, match.group(2).strip()))
        heading_path = [title for _, title in stack]
        section_start = index
    if len(lines) >= section_start:
        sections.append((list(heading_path), section_start, len(lines)))

    chunks: list[Chunk] = []
    for headings, start, end in sections:
        chunks.extend(
            _split_by_paragraphs(
                kind="document",
                path=path,
                blob_hash=blob_hash,
                lines=lines,
                start=start,
                end=end,
                heading=" > ".join(headings) if headings else None,
            )
        )
    return chunks


def chunk_code(
    *,
    path: str,
    text: str,
    blob_hash: str,
    symbols: Sequence[SymbolDefinition],
) -> list[Chunk]:
    """代码按符号定义切分；无符号文件按固定行窗口切分。"""
    lines = text.splitlines()
    if not lines:
        return []

    ranges: list[tuple[int, int, str | None]] = []
    for definition in sorted(symbols, key=lambda item: (item.line_start, -item.line_end)):
        start = max(1, definition.line_start)
        end = min(len(lines), definition.line_end)
        if end < start:
            continue
        # 嵌套符号已被外层覆盖时不重复切分
        if ranges and start >= ranges[-1][0] and end <= ranges[-1][1]:
            continue
        ranges.append((start, end, definition.name))

    if not ranges:
        ranges = [
            (start, min(start + CODE_WINDOW_LINES - 1, len(lines)), None)
            for start in range(1, len(lines) + 1, CODE_WINDOW_LINES)
        ]

    chunks: list[Chunk] = []
    for start, end, symbol_name in ranges:
        for window_start in range(start, end + 1, CODE_WINDOW_LINES):
            window_end = min(window_start + CODE_WINDOW_LINES - 1, end)
            chunk = _make_chunk(
                kind="code",
                path=path,
                blob_hash=blob_hash,
                lines=lines,
                start=window_start,
                end=window_end,
                symbol=symbol_name if window_start == start else None,
            )
            if chunk is not None:
                chunks.append(chunk)
    return chunks
