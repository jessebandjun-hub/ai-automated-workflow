"""符号索引：Tree-sitter 定义索引（docs/04 第 6 节）。

LSP 按语言按需启用，一期先提供 Tree-sitter 解析出的定义索引与基于 ripgrep 的引用检索；
实现关系（implementation）依赖 LSP，未就绪时由工具网关返回 INDEX_NOT_READY。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from services.context.ast_parser import AstParser, SymbolDefinition
from services.context.document_loader import DocumentLoader


@dataclass(frozen=True)
class FileAnalysis:
    path: str
    text: str
    symbols: list[SymbolDefinition] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)


class SymbolLookup(Protocol):
    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]: ...


class SymbolIndexer:
    """解析基线中的代码文件，产出符号定义与导入信息。"""

    def __init__(self, *, loader: DocumentLoader, parser: AstParser | None = None) -> None:
        self._loader = loader
        self._parser = parser or AstParser()

    def supports(self, path: str) -> bool:
        return self._parser.supports(path)

    def analyze(self, *, mirror_root: Path, path: str) -> FileAnalysis | None:
        if not self._parser.supports(path):
            return None
        text = self._loader.read_text(mirror_root, path)
        if text is None:
            return None
        parsed = self._parser.parse(path=path, content=text.encode("utf-8"))
        if parsed is None:
            return FileAnalysis(path=path, text=text)
        return FileAnalysis(
            path=path,
            text=text,
            symbols=parsed.symbols,
            imports=parsed.imports,
        )
