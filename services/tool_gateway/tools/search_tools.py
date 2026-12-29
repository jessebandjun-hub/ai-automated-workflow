"""检索类只读工具：code_search、document_search、symbol_search（docs/02 第 4.1、4.5 节）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.permissions.roles import PermissionLevel
from services.context.retriever import RetrievalQuery, RetrievalResult
from services.context.snapshot import ContextSnapshot
from services.tool_gateway.errors import INDEX_NOT_READY, ToolError
from services.tool_gateway.registry import ToolContext, ToolSpec, require_baseline


class CodeSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keyword: str = Field(min_length=1, max_length=200)
    file_pattern: str | None = Field(default=None, max_length=200)
    paths: list[str] = Field(default_factory=list)
    max_results: int = Field(default=50, ge=1, le=200)
    context_lines: int = Field(default=2, ge=0, le=20)
    regex: bool = False
    case_sensitive: bool = False


class DocumentSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keyword: str = Field(min_length=1, max_length=200)
    max_results: int = Field(default=20, ge=1, le=200)


class SymbolSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=200)
    kind: Literal["definition", "reference", "implementation"] = "definition"
    max_results: int = Field(default=50, ge=1, le=200)


def _ensure_index(snapshot: ContextSnapshot, index_type: str) -> None:
    """快照未锁定对应索引版本时视为索引未就绪。"""
    if index_type not in snapshot.index_versions:
        raise ToolError(
            INDEX_NOT_READY,
            "索引未就绪",
            details={"index_type": index_type, "snapshot_id": snapshot.snapshot_id},
        )


def _dump(result: RetrievalResult) -> dict[str, Any]:
    return {
        "matches": [item.model_dump(mode="json", exclude_none=True) for item in result.items],
        "total": result.total,
        "truncated": result.truncated,
        "sources": dict(result.source_counts),
    }


async def code_search(ctx: ToolContext, args: CodeSearchArgs) -> dict[str, Any]:
    """代码检索：仅索引范围内文件，遵守 ignore 与敏感路径拦截。"""
    snapshot, root = require_baseline(ctx)
    _ensure_index(snapshot, "code")
    query = RetrievalQuery(
        text=args.keyword,
        scope="code",
        file_globs=(args.file_pattern,) if args.file_pattern else (),
        paths=tuple(args.paths),
        max_results=args.max_results,
        context_lines=args.context_lines,
        regex=args.regex,
        case_sensitive=args.case_sensitive,
    )
    return _dump(
        await ctx.retriever.retrieve(
            project_id=ctx.project.id,
            root=root,
            commit=snapshot.commit,
            rules=ctx.rules,
            query=query,
        )
    )


async def document_search(ctx: ToolContext, args: DocumentSearchArgs) -> dict[str, Any]:
    """文档检索：仅项目 context.documents 范围。"""
    snapshot, root = require_baseline(ctx)
    _ensure_index(snapshot, "document")
    query = RetrievalQuery(text=args.keyword, scope="document", max_results=args.max_results)
    return _dump(
        await ctx.retriever.retrieve(
            project_id=ctx.project.id,
            root=root,
            commit=snapshot.commit,
            rules=ctx.rules,
            query=query,
        )
    )


async def symbol_search(ctx: ToolContext, args: SymbolSearchArgs) -> dict[str, Any]:
    """符号检索：定义走符号索引，引用走全词关键词检索，实现关系依赖 LSP。"""
    snapshot, root = require_baseline(ctx)
    if args.kind == "implementation":
        raise ToolError(
            INDEX_NOT_READY,
            "实现关系依赖 LSP 索引，尚未就绪",
            details={"kind": "implementation"},
        )
    _ensure_index(snapshot, "symbol" if args.kind == "definition" else "code")

    result = await ctx.retriever.search_symbols(
        project_id=ctx.project.id,
        root=root,
        commit=snapshot.commit,
        rules=ctx.rules,
        name=args.symbol,
        kind=args.kind,
        max_results=args.max_results,
    )
    payload = _dump(result)
    payload["kind"] = args.kind
    return payload


CODE_SEARCH = ToolSpec(
    name="code_search",
    permission_level=PermissionLevel.READ,
    args_model=CodeSearchArgs,
    handler=code_search,
    requires_baseline=True,
    path_fields=("file_pattern", "paths"),
)

DOCUMENT_SEARCH = ToolSpec(
    name="document_search",
    permission_level=PermissionLevel.READ,
    args_model=DocumentSearchArgs,
    handler=document_search,
    requires_baseline=True,
)

SYMBOL_SEARCH = ToolSpec(
    name="symbol_search",
    permission_level=PermissionLevel.READ,
    args_model=SymbolSearchArgs,
    handler=symbol_search,
    requires_baseline=True,
)
