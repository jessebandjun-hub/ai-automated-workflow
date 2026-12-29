"""上下文索引的持久化协议与 SQL 实现。

索引器依赖 ContextStore 协议，便于在不依赖数据库的情况下做单元测试。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models.context import ProjectIndex, ProjectSymbol
from packages.db.models.project import ProjectDoc
from services.context.ast_parser import SymbolDefinition
from services.context.document_loader import LoadedDocument

INDEX_TYPES: tuple[str, ...] = ("code", "symbol", "document", "embedding")

INDEX_VERSION_PREFIX: dict[str, str] = {
    "code": "idx",
    "symbol": "sym",
    "document": "doc",
    "embedding": "emb",
}


@dataclass(frozen=True)
class IndexRecord:
    id: uuid.UUID
    project_id: uuid.UUID
    index_type: str
    version: str
    branch: str
    commit_sha: str
    status: str
    stats: dict[str, Any] = field(default_factory=dict)
    error_message: str | None = None
    attempt: int = 1
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class DocumentRecord:
    path: str
    title: str | None
    doc_type: str | None
    blob_hash: str
    commit_sha: str
    chunk_count: int
    vector_status: str
    indexed_at: datetime | None


class ContextStore(Protocol):
    async def latest_index(
        self, *, project_id: uuid.UUID, index_type: str
    ) -> IndexRecord | None: ...

    async def begin_index(
        self,
        *,
        project_id: uuid.UUID,
        index_type: str,
        version: str,
        branch: str,
        commit_sha: str,
        attempt: int,
    ) -> IndexRecord: ...

    async def finish_index(
        self,
        *,
        index_id: uuid.UUID,
        status: str,
        stats: dict[str, Any],
        error: str | None = None,
    ) -> None: ...

    async def replace_symbols(
        self,
        *,
        project_id: uuid.UUID,
        commit_sha: str,
        symbols_by_path: Mapping[str, Sequence[SymbolDefinition]],
    ) -> None: ...

    async def delete_symbols(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None: ...

    async def clear_symbols(self, *, project_id: uuid.UUID) -> None:
        """清空项目全部符号（仅全量重建索引时使用）。"""
        ...

    async def advance_commit(self, *, project_id: uuid.UUID, commit_sha: str) -> None:
        """把未变更文件的符号与文档元数据推进到新 Commit（增量索引不重写这些行）。"""
        ...

    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]: ...

    async def replace_documents(
        self,
        *,
        project_id: uuid.UUID,
        documents: Sequence[LoadedDocument],
        vector_status: str,
    ) -> None: ...

    async def delete_documents(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None: ...

    async def list_documents(self, *, project_id: uuid.UUID) -> list[DocumentRecord]: ...


def _to_index_record(row: ProjectIndex) -> IndexRecord:
    return IndexRecord(
        id=row.id,
        project_id=row.project_id,
        index_type=row.index_type,
        version=row.version,
        branch=row.branch,
        commit_sha=row.commit_sha,
        status=row.status,
        stats=dict(row.stats or {}),
        error_message=row.error_message,
        attempt=row.attempt,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


class SqlContextStore:
    """基于 PostgreSQL 的索引元数据、文档元数据与符号索引存储。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest_index(self, *, project_id: uuid.UUID, index_type: str) -> IndexRecord | None:
        row = (
            await self._session.execute(
                select(ProjectIndex)
                .where(
                    ProjectIndex.project_id == project_id,
                    ProjectIndex.index_type == index_type,
                )
                .order_by(ProjectIndex.created_at.desc(), ProjectIndex.attempt.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return _to_index_record(row) if row is not None else None

    async def begin_index(
        self,
        *,
        project_id: uuid.UUID,
        index_type: str,
        version: str,
        branch: str,
        commit_sha: str,
        attempt: int,
    ) -> IndexRecord:
        row = ProjectIndex(
            project_id=project_id,
            index_type=index_type,
            version=version,
            branch=branch,
            commit_sha=commit_sha,
            status="running",
            attempt=attempt,
            started_at=datetime.now(UTC),
        )
        self._session.add(row)
        await self._session.flush()
        return _to_index_record(row)

    async def finish_index(
        self,
        *,
        index_id: uuid.UUID,
        status: str,
        stats: dict[str, Any],
        error: str | None = None,
    ) -> None:
        await self._session.execute(
            update(ProjectIndex)
            .where(ProjectIndex.id == index_id)
            .values(
                status=status,
                stats=stats,
                error_message=error,
                finished_at=datetime.now(UTC),
            )
        )

    async def replace_symbols(
        self,
        *,
        project_id: uuid.UUID,
        commit_sha: str,
        symbols_by_path: Mapping[str, Sequence[SymbolDefinition]],
    ) -> None:
        paths = list(symbols_by_path)
        if paths:
            await self.delete_symbols(project_id=project_id, paths=paths)
        rows = [
            ProjectSymbol(
                project_id=project_id,
                commit_sha=commit_sha,
                path=symbol.path,
                name=symbol.name,
                kind=symbol.kind,
                line_start=symbol.line_start,
                line_end=symbol.line_end,
            )
            for symbols in symbols_by_path.values()
            for symbol in symbols
        ]
        if rows:
            self._session.add_all(rows)

    async def delete_symbols(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        if not paths:
            return
        await self._session.execute(
            delete(ProjectSymbol).where(
                ProjectSymbol.project_id == project_id,
                ProjectSymbol.path.in_(list(paths)),
            )
        )

    async def clear_symbols(self, *, project_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(ProjectSymbol).where(ProjectSymbol.project_id == project_id)
        )

    async def advance_commit(self, *, project_id: uuid.UUID, commit_sha: str) -> None:
        await self._session.execute(
            update(ProjectSymbol)
            .where(
                ProjectSymbol.project_id == project_id,
                ProjectSymbol.commit_sha != commit_sha,
            )
            .values(commit_sha=commit_sha)
        )
        await self._session.execute(
            update(ProjectDoc)
            .where(ProjectDoc.project_id == project_id, ProjectDoc.commit_sha != commit_sha)
            .values(commit_sha=commit_sha)
        )

    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]:
        rows = (
            await self._session.execute(
                select(ProjectSymbol)
                .where(
                    ProjectSymbol.project_id == project_id,
                    ProjectSymbol.commit_sha == commit_sha,
                    ProjectSymbol.name == name,
                )
                .order_by(ProjectSymbol.path, ProjectSymbol.line_start)
                .limit(limit)
            )
        ).scalars()
        return [
            SymbolDefinition(
                name=row.name,
                kind=row.kind,
                path=row.path,
                line_start=row.line_start,
                line_end=row.line_end,
            )
            for row in rows
        ]

    async def replace_documents(
        self,
        *,
        project_id: uuid.UUID,
        documents: Sequence[LoadedDocument],
        vector_status: str,
    ) -> None:
        if not documents:
            return
        await self.delete_documents(project_id=project_id, paths=[doc.path for doc in documents])
        now = datetime.now(UTC)
        self._session.add_all(
            [
                ProjectDoc(
                    project_id=project_id,
                    path=document.path,
                    title=document.title,
                    doc_type=document.doc_type,
                    blob_hash=document.blob_hash,
                    commit_sha=document.commit_sha,
                    chunk_count=len(document.chunks),
                    vector_status=vector_status,
                    indexed_at=now,
                )
                for document in documents
            ]
        )

    async def delete_documents(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        if not paths:
            return
        await self._session.execute(
            delete(ProjectDoc).where(
                ProjectDoc.project_id == project_id,
                ProjectDoc.path.in_(list(paths)),
            )
        )

    async def list_documents(self, *, project_id: uuid.UUID) -> list[DocumentRecord]:
        rows = (
            await self._session.execute(
                select(ProjectDoc)
                .where(ProjectDoc.project_id == project_id)
                .order_by(ProjectDoc.path)
            )
        ).scalars()
        return [
            DocumentRecord(
                path=row.path,
                title=row.title,
                doc_type=row.doc_type,
                blob_hash=row.blob_hash,
                commit_sha=row.commit_sha,
                chunk_count=row.chunk_count,
                vector_status=row.vector_status,
                indexed_at=row.indexed_at,
            )
            for row in rows
        ]
