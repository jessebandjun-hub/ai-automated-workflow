"""上下文引擎组装：按全局配置构造 Git 提供者、索引存储、检索器与索引器（docs/04 第 6 节）。

向量存储在进程内复用，避免每次请求新建 Qdrant 客户端；未配置 embedding 模型时
build_vector_store 返回降级实现，检索退化为关键词 + 符号。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.config import Settings
from services.context.code_search import CodeSearcher
from services.context.document_loader import DocumentLoader
from services.context.embeddings import VectorStore, build_vector_store
from services.context.indexer import ContextIndexer
from services.context.retriever import HybridRetriever
from services.context.store import ContextStore, SqlContextStore
from services.context.symbol_index import SymbolIndexer
from services.integrations.gitlab.adapter import GitLabAdapter, build_git_provider
from services.project.service import ProjectInfo

_vector_store: VectorStore | None = None


def get_vector_store(settings: Settings) -> VectorStore:
    """进程级向量存储；未配置 embedding 模型时为降级实现。"""
    global _vector_store
    if _vector_store is None:
        _vector_store = build_vector_store(
            qdrant_url=settings.qdrant_url,
            qdrant_api_key=settings.qdrant_api_key.get_secret_value(),
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            batch_size=settings.index_batch_size,
        )
    return _vector_store


def build_document_loader(settings: Settings) -> DocumentLoader:
    return DocumentLoader(max_file_bytes=settings.index_max_file_bytes)


def build_store(session: AsyncSession) -> ContextStore:
    return SqlContextStore(session)


def build_git(project: ProjectInfo, settings: Settings) -> GitLabAdapter:
    """按项目构造 Git 提供者；凭证来自全局密钥配置，不落库。"""
    return build_git_provider(
        project_key=project.project_key,
        repository_url=project.repository_url,
        settings=settings,
    )


def build_retriever(
    *, session: AsyncSession, settings: Settings, vector_store: VectorStore | None = None
) -> HybridRetriever:
    return HybridRetriever(
        code_searcher=CodeSearcher(
            ripgrep_bin=settings.ripgrep_bin,
            max_file_bytes=settings.index_max_file_bytes,
        ),
        vector_store=vector_store or get_vector_store(settings),
        symbol_lookup=SqlContextStore(session),
        loader=build_document_loader(settings),
    )


def build_indexer(
    *,
    session: AsyncSession,
    settings: Settings,
    git: GitLabAdapter,
    vector_store: VectorStore | None = None,
) -> ContextIndexer:
    loader = build_document_loader(settings)
    return ContextIndexer(
        git=git,
        store=SqlContextStore(session),
        vector_store=vector_store or get_vector_store(settings),
        loader=loader,
        symbol_indexer=SymbolIndexer(loader=loader),
    )
