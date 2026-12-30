"""上下文索引与快照的内存实现：本地闭环验证与单测使用，不提供持久化。

InMemoryContextStore 同时满足 ContextStore 与 SymbolLookup 协议，
因此可以直接作为混合检索器的符号查询源。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from services.context.ast_parser import SymbolDefinition
from services.context.document_loader import LoadedDocument
from services.context.snapshot import ContextSnapshot
from services.context.store import DocumentRecord, IndexRecord


class InMemoryContextStore:
    """索引版本、符号定义与文档元数据的内存存储。"""

    def __init__(self) -> None:
        self._indexes: dict[tuple[uuid.UUID, str], list[IndexRecord]] = {}
        self._records: dict[uuid.UUID, IndexRecord] = {}
        self._symbols: dict[uuid.UUID, dict[str, list[SymbolDefinition]]] = {}
        self._symbol_commits: dict[uuid.UUID, str] = {}
        self._documents: dict[uuid.UUID, dict[str, DocumentRecord]] = {}

    # ------------------------------------------------------------------ 索引版本
    async def latest_index(self, *, project_id: uuid.UUID, index_type: str) -> IndexRecord | None:
        records = self._indexes.get((project_id, index_type))
        return records[-1] if records else None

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
        record = IndexRecord(
            id=uuid.uuid4(),
            project_id=project_id,
            index_type=index_type,
            version=version,
            branch=branch,
            commit_sha=commit_sha,
            status="running",
            stats={},
            error_message=None,
            attempt=attempt,
            started_at=datetime.now(UTC),
            finished_at=None,
        )
        self._records[record.id] = record
        self._indexes.setdefault((project_id, index_type), []).append(record)
        return record

    async def finish_index(
        self,
        *,
        index_id: uuid.UUID,
        status: str,
        stats: dict[str, Any],
        error: str | None = None,
    ) -> None:
        record = self._records[index_id]
        updated = replace(
            record,
            status=status,
            stats=dict(stats),
            error_message=error,
            finished_at=datetime.now(UTC),
        )
        self._records[index_id] = updated
        bucket = self._indexes[(record.project_id, record.index_type)]
        for position, item in enumerate(bucket):
            if item.id == index_id:
                bucket[position] = updated
                break

    # ------------------------------------------------------------------ 符号
    async def replace_symbols(
        self,
        *,
        project_id: uuid.UUID,
        commit_sha: str,
        symbols_by_path: Mapping[str, Sequence[SymbolDefinition]],
    ) -> None:
        bucket = self._symbols.setdefault(project_id, {})
        for path, symbols in symbols_by_path.items():
            bucket[path] = list(symbols)
        self._symbol_commits[project_id] = commit_sha

    async def delete_symbols(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        bucket = self._symbols.setdefault(project_id, {})
        for path in paths:
            bucket.pop(path, None)

    async def clear_symbols(self, *, project_id: uuid.UUID) -> None:
        self._symbols[project_id] = {}

    async def advance_commit(self, *, project_id: uuid.UUID, commit_sha: str) -> None:
        self._symbol_commits[project_id] = commit_sha
        documents = self._documents.get(project_id, {})
        for path, record in list(documents.items()):
            documents[path] = replace(record, commit_sha=commit_sha)

    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]:
        indexed_commit = self._symbol_commits.get(project_id)
        if indexed_commit is not None and indexed_commit != commit_sha:
            # 符号索引尚未推进到该 Commit，按未就绪处理
            return []
        matches = [
            symbol
            for symbols in self._symbols.get(project_id, {}).values()
            for symbol in symbols
            if symbol.name == name
        ]
        return matches[:limit]

    # ------------------------------------------------------------------ 文档
    async def replace_documents(
        self,
        *,
        project_id: uuid.UUID,
        documents: Sequence[LoadedDocument],
        vector_status: str,
    ) -> None:
        bucket = self._documents.setdefault(project_id, {})
        for document in documents:
            bucket[document.path] = DocumentRecord(
                path=document.path,
                title=document.title,
                doc_type=document.doc_type,
                blob_hash=document.blob_hash,
                commit_sha=document.commit_sha,
                chunk_count=len(document.chunks),
                vector_status=vector_status,
                indexed_at=datetime.now(UTC),
            )

    async def delete_documents(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        bucket = self._documents.setdefault(project_id, {})
        for path in paths:
            bucket.pop(path, None)

    async def list_documents(self, *, project_id: uuid.UUID) -> list[DocumentRecord]:
        return list(self._documents.get(project_id, {}).values())


class InMemorySnapshotStore:
    """快照的内存存储：满足 SnapshotProvider，并保留任务绑定信息供验证。"""

    def __init__(self) -> None:
        self._snapshots: dict[str, ContextSnapshot] = {}
        self._bindings: dict[str, dict[str, Any]] = {}

    async def save(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        stage: str,
        snapshot: ContextSnapshot,
        payload: dict[str, Any] | None = None,
    ) -> str:
        self._snapshots[snapshot.snapshot_id] = snapshot
        self._bindings[snapshot.snapshot_id] = {
            "task_id": task_id,
            "task_version": task_version,
            "stage": stage,
            "payload": dict(payload or {}),
        }
        return snapshot.snapshot_id

    async def get_snapshot(self, *, snapshot_id: str) -> ContextSnapshot | None:
        return self._snapshots.get(snapshot_id)

    async def update_payload(
        self, *, task_id: uuid.UUID, task_version: int, snapshot_id: str, payload: Mapping[str, Any]
    ) -> bool:
        binding = self._bindings.get(snapshot_id)
        if (
            binding is None
            or binding["task_id"] != task_id
            or binding["task_version"] != task_version
        ):
            return False
        binding["payload"] = {**binding["payload"], **dict(payload)}
        return True

    def binding_of(self, snapshot_id: str) -> dict[str, Any]:
        return dict(self._bindings[snapshot_id])
