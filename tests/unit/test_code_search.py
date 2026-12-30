"""代码检索：ripgrep 封装、路径规则过滤与 Evidence 规范化。"""

from __future__ import annotations

from pathlib import Path

import pytest

from packages.common.errors import InvalidArgumentError, UpstreamError
from services.context.code_search import CodeQuery, CodeSearcher
from services.project.ignore_rules import PathRules

COMMIT = "a" * 40


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "def handler(event):\n    # handler 入口\n    return handler_name\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "other.py").write_text("value = 'handler'\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\nhandler 说明\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("handler()\n", encoding="utf-8")
    (tmp_path / "credentials.json").write_text('{"handler": "secret"}\n', encoding="utf-8")
    return tmp_path


@pytest.fixture
def rules() -> PathRules:
    return PathRules(
        code_include=["src/**"],
        documents=["docs/**/*.md"],
        ignore=["node_modules"],
    )


@pytest.fixture
def searcher() -> CodeSearcher:
    return CodeSearcher()


async def test_search_returns_evidence_with_commit_and_hash(
    searcher: CodeSearcher, root: Path, rules: PathRules
) -> None:
    result = await searcher.search(
        root=root,
        commit=COMMIT,
        query=CodeQuery(pattern="handler", case_sensitive=False, context_lines=1),
        rules=rules,
    )

    assert result.total >= 2
    paths = {evidence.path for evidence in result.matches}
    assert paths == {"src/app.py", "src/other.py"}
    for evidence in result.matches:
        assert evidence.commit == COMMIT
        assert evidence.snippet_hash is not None
        assert evidence.snippet_hash.startswith("sha256:")
        assert evidence.source == "keyword"
        assert evidence.line_start is not None
        assert evidence.line_end is not None
        assert evidence.line_start <= evidence.line_end


async def test_search_respects_scope_and_sensitive_paths(
    searcher: CodeSearcher, root: Path, rules: PathRules
) -> None:
    # 依赖目录与敏感文件即使命中也不返回
    result = await searcher.search(
        root=root,
        commit=COMMIT,
        query=CodeQuery(pattern="handler", case_sensitive=False),
        rules=rules,
    )
    assert all(not evidence.path.startswith("node_modules") for evidence in result.matches)
    assert all(evidence.path != "credentials.json" for evidence in result.matches)

    # 文档检索由调用方传入 path_filter
    documents = await searcher.search(
        root=root,
        commit=COMMIT,
        query=CodeQuery(pattern="handler", case_sensitive=False),
        rules=rules,
        path_filter=rules.is_document_searchable,
    )
    assert {evidence.path for evidence in documents.matches} == {"docs/guide.md"}


async def test_search_truncates_at_max_results(
    searcher: CodeSearcher, root: Path, rules: PathRules
) -> None:
    result = await searcher.search(
        root=root,
        commit=COMMIT,
        query=CodeQuery(pattern="handler", case_sensitive=False, max_results=1),
        rules=rules,
    )
    assert len(result.matches) == 1
    assert result.truncated


async def test_invalid_query_is_rejected(
    searcher: CodeSearcher, root: Path, rules: PathRules
) -> None:
    with pytest.raises(InvalidArgumentError):
        await searcher.search(root=root, commit=COMMIT, query=CodeQuery(pattern="   "), rules=rules)
    for path in ("../outside", r"..\outside", r"C:\outside", r"\outside", r"\\host\share"):
        with pytest.raises(InvalidArgumentError):
            await searcher.search(
                root=root,
                commit=COMMIT,
                query=CodeQuery(pattern="handler", paths=(path,)),
                rules=rules,
            )


async def test_missing_ripgrep_has_actionable_error(root: Path, rules: PathRules) -> None:
    searcher = CodeSearcher(ripgrep_bin=str(root / "missing-rg.exe"))
    with pytest.raises(UpstreamError, match="EDA_RIPGREP_BIN") as failure:
        await searcher.search(
            root=root, commit=COMMIT, query=CodeQuery(pattern="handler"), rules=rules
        )
    assert failure.value.details == {"reason": "ripgrep_missing"}
    with pytest.raises(UpstreamError, match="EDA_RIPGREP_BIN"):
        await searcher.version()


async def test_ripgrep_version(searcher: CodeSearcher) -> None:
    assert "ripgrep" in await searcher.version()
