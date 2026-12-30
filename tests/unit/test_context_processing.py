"""语法解析、切分与文档加载。"""

from __future__ import annotations

from pathlib import Path

import pytest

from services.context.ast_parser import AstParser
from services.context.chunker import chunk_code, chunk_markdown, compute_chunk_hash
from services.context.document_loader import DocumentLoader
from services.context.repo_cache import TreeEntry
from services.context.symbol_index import SymbolIndexer
from services.project.ignore_rules import PathRules

PYTHON_SOURCE = """\
import os
from pathlib import Path


class UserService:
    def find(self, user_id: str) -> str:
        return os.environ.get("USER", user_id)


def main() -> None:
    UserService().find("1")
"""

VUE_SOURCE = """\
<template>
  <div>{{ title }}</div>
</template>

<script setup lang="ts">
import { ref } from 'vue'

const title = ref('标题')

function refresh(): void {
  title.value = '刷新'
}
</script>
"""


def test_parse_python_definitions() -> None:
    parser = AstParser()
    assert parser.supports("src/app.py")

    parsed = parser.parse(path="src/app.py", content=PYTHON_SOURCE.encode("utf-8"))
    assert parsed is not None
    assert parsed.language == "python"

    symbols = {(symbol.name, symbol.kind) for symbol in parsed.symbols}
    assert ("UserService", "class") in symbols
    assert ("main", "function") in symbols
    assert any(symbol.name == "find" for symbol in parsed.symbols)
    assert "os" in parsed.imports

    service = next(symbol for symbol in parsed.symbols if symbol.name == "UserService")
    assert service.path == "src/app.py"
    assert service.line_start == 5
    assert service.line_end >= service.line_start


def test_parse_vue_keeps_original_line_numbers() -> None:
    parsed = AstParser().parse(path="src/App.vue", content=VUE_SOURCE.encode("utf-8"))
    assert parsed is not None

    refresh = next(symbol for symbol in parsed.symbols if symbol.name == "refresh")
    # refresh 定义在 <script> 块内，行号需换算回原文件
    assert refresh.line_start == 10
    assert "vue" in parsed.imports


def test_unsupported_suffix_is_skipped() -> None:
    parser = AstParser()
    assert not parser.supports("README.md")
    assert parser.parse(path="README.md", content=b"# title") is None


def test_chunk_markdown_keeps_heading_path() -> None:
    text = "# 架构\n\n概述内容\n\n## 模块\n\n模块说明\n"
    chunks = chunk_markdown(path="docs/arch.md", text=text, blob_hash="blob-1")

    headings = [chunk.heading for chunk in chunks]
    assert "架构" in headings
    assert "架构 > 模块" in headings
    for chunk in chunks:
        assert chunk.kind == "document"
        assert chunk.blob_hash == "blob-1"
        assert chunk.chunk_hash == compute_chunk_hash(chunk.text)


def test_chunk_code_uses_symbols_then_windows() -> None:
    parsed = AstParser().parse(path="src/app.py", content=PYTHON_SOURCE.encode("utf-8"))
    assert parsed is not None

    chunks = chunk_code(
        path="src/app.py", text=PYTHON_SOURCE, blob_hash="blob-2", symbols=parsed.symbols
    )
    assert chunks
    assert all(chunk.kind == "code" for chunk in chunks)
    assert any(chunk.symbol == "main" for chunk in chunks)

    # 无符号信息时按固定行窗口切分
    windowed = chunk_code(
        path="src/plain.txt",
        text="\n".join(str(index) for index in range(200)),
        blob_hash="b",
        symbols=[],
    )
    assert len(windowed) == 4
    assert windowed[0].line_start == 1
    assert windowed[-1].line_end == 200


def test_document_loader_reads_and_rejects(tmp_path: Path) -> None:
    loader = DocumentLoader(max_file_bytes=64)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\n正文\n", encoding="utf-8")
    (tmp_path / "docs" / "big.md").write_text("x" * 128, encoding="utf-8")
    (tmp_path / "docs" / "binary.md").write_bytes(b"\x00\x01\x02")
    (tmp_path / "outside.md").write_text("# 外部\n", encoding="utf-8")

    assert loader.max_file_bytes == 64
    assert loader.read_text(tmp_path, "docs/guide.md") is not None
    assert loader.read_text(tmp_path, "docs/big.md") is None
    assert loader.read_text(tmp_path, "docs/binary.md") is None
    assert loader.read_text(tmp_path / "docs", "../outside.md") is None


def test_document_loader_checks_symlink_before_resolving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 不依赖系统创建链接权限，也能验证读取前的链接判断。
    candidate = tmp_path / "guide.md"
    candidate.write_text("# 指南\n", encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == candidate)
    assert DocumentLoader().read_text(tmp_path, "guide.md") is None


def test_document_loader_rejects_internal_symlink(tmp_path: Path) -> None:
    target = tmp_path / "guide.md"
    target.write_text("# 指南\n", encoding="utf-8")
    try:
        (tmp_path / "link.md").symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows 当前用户无符号链接权限；启用开发者模式后可验证真实链接")
        raise
    loader = DocumentLoader()
    assert loader.read_text(tmp_path, "guide.md") is not None
    assert loader.read_text(tmp_path, "link.md") is None


def test_load_document_and_iteration(tmp_path: Path) -> None:
    loader = DocumentLoader()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\n正文\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")

    entry = TreeEntry(path="docs/guide.md", blob_hash="blob-3", size=16)
    document = loader.load_document(mirror_root=tmp_path, entry=entry, commit_sha="c" * 40)
    assert document is not None
    assert document.title == "指南"
    assert document.doc_type == "markdown"
    assert document.commit_sha == "c" * 40
    assert document.chunks

    rules = PathRules(documents=["docs/**/*.md"], code_include=["src/**"])
    entries = [
        entry,
        TreeEntry(path="src/app.py", blob_hash="blob-4", size=10),
        TreeEntry(path="docs/missing.md", blob_hash="blob-5", size=10),
    ]
    loaded = list(
        loader.iter_documents(
            mirror_root=tmp_path, entries=entries, rules=rules, commit_sha="c" * 40
        )
    )
    assert [item.path for item in loaded] == ["docs/guide.md"]


def test_symbol_indexer_analyzes_supported_files(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(PYTHON_SOURCE, encoding="utf-8")
    (tmp_path / "src" / "note.md").write_text("# 说明\n", encoding="utf-8")

    indexer = SymbolIndexer(loader=DocumentLoader())
    assert indexer.supports("src/app.py")
    assert not indexer.supports("src/note.md")

    analysis = indexer.analyze(mirror_root=tmp_path, path="src/app.py")
    assert analysis is not None
    assert analysis.path == "src/app.py"
    assert any(symbol.name == "UserService" for symbol in analysis.symbols)
    assert indexer.analyze(mirror_root=tmp_path, path="src/missing.py") is None
