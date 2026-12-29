"""混合检索：关键词 + 向量 + 符号融合去重，统一输出 Evidence。"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from packages.common.errors import InvalidArgumentError
from services.context.ast_parser import SymbolDefinition
from services.context.code_search import CodeSearcher
from services.context.document_loader import DocumentLoader
from services.context.embeddings import NullVectorStore, VectorHit
from services.context.retriever import HybridRetriever, RetrievalQuery
from services.project.ignore_rules import PathRules

COMMIT = "b" * 40
PROJECT_ID = uuid.uuid4()


class FakeSymbolLookup:
    def __init__(self, symbols: list[SymbolDefinition]) -> None:
        self._symbols = symbols

    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]:
        assert project_id == PROJECT_ID
        assert commit_sha == COMMIT
        return [symbol for symbol in self._symbols if symbol.name == name][:limit]


class FakeVectorStore(NullVectorStore):
    def __init__(self, hits: list[VectorHit]) -> None:
        self._hits = hits

    async def search(
        self, *, project_id: uuid.UUID, query: str, kinds: tuple[str, ...], limit: int
    ) -> list[VectorHit]:
        return [hit for hit in self._hits if hit.kind in kinds][:limit]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "def handler(event):\n    return event\n\n\ndef main():\n    handler(None)\n",
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\nhandler 调用说明\n", encoding="utf-8")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "token.txt").write_text("handler token\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def rules() -> PathRules:
    return PathRules(
        code_include=["src/**"],
        documents=["docs/**/*.md"],
        ignore=["secrets"],
    )


def _retriever(root: Path, *, vector_hits: list[VectorHit] | None = None) -> HybridRetriever:
    del root
    return HybridRetriever(
        code_searcher=CodeSearcher(),
        vector_store=FakeVectorStore(vector_hits or []),
        symbol_lookup=FakeSymbolLookup(
            [
                SymbolDefinition(
                    name="handler", kind="function", path="src/app.py", line_start=1, line_end=2
                )
            ]
        ),
        loader=DocumentLoader(),
    )


async def test_retrieve_fuses_sources_and_dedupes(root: Path, rules: PathRules) -> None:
    retriever = _retriever(root)

    result = await retriever.retrieve(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        query=RetrievalQuery(text="handler", scope="code", context_lines=1),
    )

    # 符号定义与关键词命中分处不同行区间，两路都保留；同路径多来源获得融合加分
    assert {item.source for item in result.items} == {"symbol", "keyword"}
    assert all(item.path == "src/app.py" for item in result.items)
    assert result.items[0].source == "symbol"
    assert result.items[0].score == pytest.approx(1.25)
    assert result.items[1].score == pytest.approx(1.15)
    for item in result.items:
        assert item.commit == COMMIT
        assert item.snippet_hash is not None


async def test_retrieve_dedupes_overlapping_hits(root: Path, rules: PathRules) -> None:
    retriever = _retriever(
        root,
        vector_hits=[
            VectorHit(
                path="src/app.py",
                line_start=1,
                line_end=2,
                text="def handler(event):\n    return event",
                chunk_hash="sha256:chunk",
                kind="code",
                symbol="handler",
                heading=None,
                score=0.8,
            )
        ],
    )

    result = await retriever.retrieve(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        query=RetrievalQuery(text="handler", scope="code", context_lines=1),
    )

    # 向量片段与符号定义区间重叠：只保留得分最高的一条
    definitions = [item for item in result.items if item.line_start == 1]
    assert len(definitions) == 1
    assert definitions[0].source == "symbol"
    assert len({item.evidence_id for item in result.items}) == len(result.items)


async def test_retrieve_document_scope_only_returns_documents(root: Path, rules: PathRules) -> None:
    retriever = _retriever(root)
    result = await retriever.retrieve(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        query=RetrievalQuery(text="handler", scope="document"),
    )

    assert [item.path for item in result.items] == ["docs/guide.md"]
    assert all(item.type == "document" for item in result.items)


async def test_retrieve_filters_ignored_and_sensitive_paths(root: Path, rules: PathRules) -> None:
    retriever = _retriever(
        root,
        vector_hits=[
            VectorHit(
                path="secrets/token.txt",
                line_start=1,
                line_end=1,
                text="handler token",
                chunk_hash="sha256:secret",
                kind="code",
                symbol=None,
                heading=None,
                score=0.99,
            )
        ],
    )

    result = await retriever.retrieve(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        query=RetrievalQuery(text="handler", scope="all"),
    )
    assert all(item.path != "secrets/token.txt" for item in result.items)


async def test_search_symbols_definition_and_reference(root: Path, rules: PathRules) -> None:
    retriever = _retriever(root)

    definitions = await retriever.search_symbols(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        name="handler",
        kind="definition",
        max_results=10,
    )
    assert [item.source for item in definitions.items] == ["symbol"]
    assert definitions.items[0].symbol == "handler"

    references = await retriever.search_symbols(
        project_id=PROJECT_ID,
        root=root,
        commit=COMMIT,
        rules=rules,
        name="handler",
        kind="reference",
        max_results=10,
    )
    assert references.items
    assert all(item.note == "reference" for item in references.items)


async def test_invalid_query_is_rejected(root: Path, rules: PathRules) -> None:
    retriever = _retriever(root)
    with pytest.raises(InvalidArgumentError):
        await retriever.retrieve(
            project_id=PROJECT_ID,
            root=root,
            commit=COMMIT,
            rules=rules,
            query=RetrievalQuery(text="  "),
        )
    with pytest.raises(InvalidArgumentError):
        await retriever.retrieve(
            project_id=PROJECT_ID,
            root=root,
            commit=COMMIT,
            rules=rules,
            query=RetrievalQuery(text="handler", max_results=0),
        )
