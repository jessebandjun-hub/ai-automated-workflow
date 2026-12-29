"""混合检索：关键词（ripgrep）+ 向量（Qdrant）+ 符号（Tree-sitter 索引）融合（docs/04 第 6 节）。

融合规则：
1. 三路召回各自产出 Evidence，命中 Commit 一律取当前索引 Commit，保证证据可回溯；
2. 先按 evidence_id 去重，再对同一路径下行区间重叠的证据只保留得分最高的一条；
3. 同一路径被多路同时命中时加分（多路互证），最终按得分降序截断到 Top-N。
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from packages.common.errors import InvalidArgumentError
from packages.schemas.evidence import Evidence, compute_snippet_hash, make_evidence_id
from services.context.code_search import (
    MAX_PATTERN_LENGTH,
    MAX_RESULTS_LIMIT,
    CodeQuery,
    CodeSearcher,
)
from services.context.document_loader import DocumentLoader
from services.context.embeddings import VectorStore
from services.context.symbol_index import SymbolLookup
from services.project.ignore_rules import PathRules

RetrievalScope = Literal["code", "document", "all"]

# 各路召回的基础权重：符号定义最精确，向量用于语义补充
SOURCE_WEIGHTS: dict[str, float] = {"keyword": 1.0, "vector": 0.9, "symbol": 1.1}
# 同一路径被多路同时命中的加分
FUSION_BONUS = 0.15
MAX_SYMBOL_SNIPPET_LINES = 60
MAX_SNIPPET_CHARS = 4000
_CANDIDATE_FACTOR = 2
_MIN_CANDIDATES = 20


@dataclass(frozen=True)
class RetrievalQuery:
    text: str
    scope: RetrievalScope = "code"
    file_globs: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    max_results: int = 20
    context_lines: int = 2
    case_sensitive: bool = False
    regex: bool = False
    word_boundary: bool = False

    def validate(self) -> None:
        if not self.text or not self.text.strip():
            raise InvalidArgumentError("检索关键词不能为空")
        if len(self.text) > MAX_PATTERN_LENGTH:
            raise InvalidArgumentError("检索关键词过长", details={"max_length": MAX_PATTERN_LENGTH})
        if not 1 <= self.max_results <= MAX_RESULTS_LIMIT:
            raise InvalidArgumentError("max_results 超出范围", details={"max": MAX_RESULTS_LIMIT})
        if self.scope not in ("code", "document", "all"):
            raise InvalidArgumentError("scope 非法", details={"scope": self.scope})


@dataclass
class RetrievalResult:
    items: list[Evidence] = field(default_factory=list)
    total: int = 0
    truncated: bool = False
    source_counts: dict[str, int] = field(default_factory=dict)


def _overlaps(left: Evidence, right: Evidence) -> bool:
    if left.path != right.path or left.line_start is None or right.line_start is None:
        return False
    left_end = left.line_end if left.line_end is not None else left.line_start
    right_end = right.line_end if right.line_end is not None else right.line_start
    return left.line_start <= right_end and right.line_start <= left_end


def _rank_key(evidence: Evidence) -> tuple[float, str, int]:
    return (-(evidence.score or 0.0), evidence.path or "", evidence.line_start or 0)


class HybridRetriever:
    """关键词 + 向量 + 符号三路召回并融合为统一 Evidence 列表。"""

    def __init__(
        self,
        *,
        code_searcher: CodeSearcher,
        vector_store: VectorStore,
        symbol_lookup: SymbolLookup | None = None,
        loader: DocumentLoader | None = None,
    ) -> None:
        self._code_searcher = code_searcher
        self._vector_store = vector_store
        self._symbol_lookup = symbol_lookup
        self._loader = loader or DocumentLoader()

    async def retrieve(
        self,
        *,
        project_id: uuid.UUID,
        root: Path,
        commit: str,
        rules: PathRules,
        query: RetrievalQuery,
    ) -> RetrievalResult:
        """在指定 Commit 的只读基线上执行混合检索。

        root 为基线目录，commit 为当前索引 Commit；向量命中的 Commit 一律取该值。
        """
        query.validate()
        candidates: list[Evidence] = []
        if query.scope in ("code", "all"):
            candidates.extend(await self._keyword(root, commit, rules, query, scope="code"))
            candidates.extend(await self._symbols(project_id, root, commit, rules, query))
        if query.scope in ("document", "all"):
            candidates.extend(await self._keyword(root, commit, rules, query, scope="document"))
        candidates.extend(await self._vector(project_id, commit, rules, query))
        return self._fuse(candidates, query.max_results)

    async def search_symbols(
        self,
        *,
        project_id: uuid.UUID,
        root: Path,
        commit: str,
        rules: PathRules,
        name: str,
        kind: Literal["definition", "reference"],
        max_results: int,
    ) -> RetrievalResult:
        """符号检索：definition 走符号索引，reference 走全词关键词检索。"""
        query = RetrievalQuery(
            text=name,
            scope="code",
            word_boundary=True,
            case_sensitive=True,
            max_results=max_results,
        )
        query.validate()
        if kind == "definition":
            candidates = await self._symbols(project_id, root, commit, rules, query)
        else:
            candidates = await self._keyword(root, commit, rules, query, scope="code")
            for candidate in candidates:
                candidate.note = "reference"
        return self._fuse(candidates, max_results)

    # ------------------------------------------------------------------ 各路召回
    async def _keyword(
        self,
        root: Path,
        commit: str,
        rules: PathRules,
        query: RetrievalQuery,
        *,
        scope: Literal["code", "document"],
    ) -> list[Evidence]:
        if scope == "document":
            if not rules.document_patterns:
                return []
            path_filter = rules.is_document_searchable
            file_globs = (*query.file_globs, *rules.document_patterns)
        else:
            path_filter = None
            file_globs = query.file_globs

        code_query = CodeQuery(
            pattern=query.text,
            regex=query.regex,
            word_boundary=query.word_boundary,
            case_sensitive=query.case_sensitive,
            file_globs=file_globs,
            paths=query.paths,
            max_results=self._candidate_limit(query.max_results),
            context_lines=query.context_lines,
        )
        result = await self._code_searcher.search(
            root=root,
            commit=commit,
            query=code_query,
            rules=rules,
            path_filter=path_filter,
        )
        if scope == "code":
            return [
                evidence.model_copy(update={"score": SOURCE_WEIGHTS["keyword"]})
                for evidence in result.matches
            ]
        return [
            evidence.model_copy(update={"type": "document", "score": SOURCE_WEIGHTS["keyword"]})
            for evidence in result.matches
        ]

    async def _vector(
        self,
        project_id: uuid.UUID,
        commit: str,
        rules: PathRules,
        query: RetrievalQuery,
    ) -> list[Evidence]:
        if query.scope == "code":
            kinds: tuple[str, ...] = ("code",)
        elif query.scope == "document":
            kinds = ("document",)
        else:
            kinds = ("code", "document")

        hits = await self._vector_store.search(
            project_id=project_id,
            query=query.text,
            kinds=kinds,
            limit=self._candidate_limit(query.max_results),
        )
        evidences: list[Evidence] = []
        for hit in hits:
            if hit.kind == "document":
                if not rules.is_document_searchable(hit.path):
                    continue
                evidence_type = "document"
            else:
                if not rules.is_searchable(hit.path):
                    continue
                evidence_type = "code"

            snippet = hit.text[:MAX_SNIPPET_CHARS]
            snippet_hash = compute_snippet_hash(snippet)
            evidences.append(
                Evidence(
                    evidence_id=make_evidence_id(
                        hit.path, str(hit.line_start), str(hit.line_end), snippet_hash
                    ),
                    type=evidence_type,
                    path=hit.path,
                    line_start=hit.line_start,
                    line_end=hit.line_end,
                    commit=commit,
                    snippet_hash=snippet_hash,
                    symbol=hit.symbol,
                    note=hit.heading,
                    snippet=snippet,
                    score=round(hit.score * SOURCE_WEIGHTS["vector"], 4),
                    source="vector",
                )
            )
        return evidences

    async def _symbols(
        self,
        project_id: uuid.UUID,
        root: Path,
        commit: str,
        rules: PathRules,
        query: RetrievalQuery,
    ) -> list[Evidence]:
        name = query.text.strip()
        # 符号名不含空白，含空白时不可能是单个标识符，直接跳过符号召回
        if self._symbol_lookup is None or not name or any(char.isspace() for char in name):
            return []

        definitions = await self._symbol_lookup.find_symbols(
            project_id=project_id,
            commit_sha=commit,
            name=name,
            limit=self._candidate_limit(query.max_results),
        )
        evidences: list[Evidence] = []
        for definition in definitions:
            if not rules.is_searchable(definition.path):
                continue
            snippet = self._read_snippet(
                root, definition.path, definition.line_start, definition.line_end
            )
            if snippet is None:
                continue
            snippet_hash = compute_snippet_hash(snippet)
            evidences.append(
                Evidence(
                    evidence_id=make_evidence_id(
                        definition.path,
                        str(definition.line_start),
                        str(definition.line_end),
                        snippet_hash,
                    ),
                    type="code",
                    path=definition.path,
                    line_start=definition.line_start,
                    line_end=definition.line_end,
                    commit=commit,
                    snippet_hash=snippet_hash,
                    symbol=definition.name,
                    note=definition.kind,
                    snippet=snippet,
                    score=SOURCE_WEIGHTS["symbol"],
                    source="symbol",
                )
            )
        return evidences

    def _read_snippet(self, root: Path, path: str, line_start: int, line_end: int) -> str | None:
        """读取符号定义所在行区间；文件不可读（越界、二进制、超大）时返回 None。"""
        text = self._loader.read_text(root, path)
        if text is None:
            return None
        lines = text.splitlines()
        start = max(1, line_start)
        end = min(len(lines), line_end, start + MAX_SYMBOL_SNIPPET_LINES - 1)
        if end < start:
            return None
        snippet = "\n".join(lines[start - 1 : end]).strip("\n")
        return snippet[:MAX_SNIPPET_CHARS] if snippet.strip() else None

    @staticmethod
    def _candidate_limit(max_results: int) -> int:
        return min(MAX_RESULTS_LIMIT, max(max_results * _CANDIDATE_FACTOR, _MIN_CANDIDATES))

    # ------------------------------------------------------------------ 融合
    def _fuse(self, candidates: Sequence[Evidence], max_results: int) -> RetrievalResult:
        by_id: dict[str, Evidence] = {}
        for candidate in candidates:
            existing = by_id.get(candidate.evidence_id)
            if existing is None or (candidate.score or 0.0) > (existing.score or 0.0):
                by_id[candidate.evidence_id] = candidate

        kept: list[Evidence] = []
        for candidate in sorted(by_id.values(), key=_rank_key):
            if any(_overlaps(candidate, other) for other in kept):
                continue
            kept.append(candidate)

        sources_by_path: dict[str, set[str]] = {}
        for evidence in kept:
            sources_by_path.setdefault(evidence.path or "", set()).add(evidence.source or "")

        for evidence in kept:
            bonus = FUSION_BONUS * (len(sources_by_path[evidence.path or ""]) - 1)
            evidence.score = round((evidence.score or 0.0) + bonus, 4)

        kept.sort(key=_rank_key)
        result = RetrievalResult(
            total=len(kept),
            truncated=len(kept) > max_results,
            source_counts=dict(Counter(item.source or "unknown" for item in kept)),
        )
        result.items = kept[:max_results]
        return result
