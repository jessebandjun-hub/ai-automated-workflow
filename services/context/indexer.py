"""增量索引调度（docs/04 第 6 节）。

索引维度为「项目 + 分支 + Commit」：Commit 变化触发增量更新（按变更文件列表），
失败文件记入 stats.failed_files 并在下次同步时重试；索引版本号单调递增。
四类索引各自独立记录版本与状态：code（基线与范围统计）、symbol（符号定义）、
document（文档元数据）、embedding（向量片段）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.common.errors import StateConflictError
from services.context.ast_parser import SymbolDefinition
from services.context.chunker import Chunk, chunk_code
from services.context.document_loader import DocumentLoader
from services.context.embeddings import NullVectorStore, VectorStore
from services.context.git_provider import GitProvider
from services.context.repo_cache import TreeEntry
from services.context.store import (
    INDEX_TYPES,
    INDEX_VERSION_PREFIX,
    ContextStore,
    IndexRecord,
)
from services.context.symbol_index import SymbolIndexer
from services.project.ignore_rules import PathRules

MAX_ERROR_MESSAGE_CHARS = 500
_UNREADABLE = "unreadable"


def _rules_fingerprint(rules: PathRules) -> str:
    """索引范围规则指纹：规则变化但 Commit 未变时也必须重建索引。"""
    payload = {
        "code_include": list(rules.code_include_patterns),
        "documents": list(rules.document_patterns),
        "ignore": list(rules.ignore_patterns),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class SyncResult:
    project_id: uuid.UUID
    branch: str
    commit: str
    full: bool
    changed_files: int
    indexes: dict[str, IndexRecord]

    @property
    def failed_types(self) -> list[str]:
        return [name for name, record in self.indexes.items() if record.status != "succeeded"]


class ContextIndexer:
    """同步仓库并按变更文件增量更新四类索引。"""

    def __init__(
        self,
        *,
        git: GitProvider,
        store: ContextStore,
        vector_store: VectorStore,
        loader: DocumentLoader | None = None,
        symbol_indexer: SymbolIndexer | None = None,
    ) -> None:
        self._git = git
        self._store = store
        self._vector_store = vector_store
        self._loader = loader or DocumentLoader()
        self._symbol_indexer = symbol_indexer or SymbolIndexer(loader=self._loader)
        self._vector_enabled = not isinstance(vector_store, NullVectorStore)
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}

    async def sync(
        self, *, project_id: uuid.UUID, branch: str, rules: PathRules, full: bool = False
    ) -> SyncResult:
        """fetch → 解析分支 Commit → 增量（或全量）更新索引。"""
        await self._git.sync()
        commit = await self._git.resolve_commit(branch)
        return await self.build(
            project_id=project_id, branch=branch, commit=commit, rules=rules, full=full
        )

    async def build(
        self,
        *,
        project_id: uuid.UUID,
        branch: str,
        commit: str,
        rules: PathRules,
        full: bool = False,
    ) -> SyncResult:
        """在指定 Commit 上更新索引；同一项目已有运行中的索引时拒绝。"""
        lock = self._locks.setdefault(project_id, asyncio.Lock())
        async with lock:
            latest = {
                index_type: await self._store.latest_index(
                    project_id=project_id, index_type=index_type
                )
                for index_type in INDEX_TYPES
            }
            self._ensure_not_running(latest)
            incomplete = [
                name
                for name, record in latest.items()
                if record is None or record.status != "succeeded"
            ]
            fingerprint = _rules_fingerprint(rules)
            stale_rules = any(
                record is not None and record.stats.get("rules_fingerprint") != fingerprint
                for record in latest.values()
            )
            if (incomplete or stale_rules) and not full:
                # 索引缺失、整体失败或规则变化时无法只靠变更文件恢复，按全量重跑避免漏索引
                full = True
            base = self._base_commit(latest["code"], commit=commit, full=full)
            retry = self._retry_paths(latest)
            if base == commit and not full and not retry:
                # 基线未变化且没有待重试文件：不产生新的索引版本
                return SyncResult(
                    project_id=project_id,
                    branch=branch,
                    commit=commit,
                    full=False,
                    changed_files=0,
                    indexes={name: record for name, record in latest.items() if record is not None},
                )

            root = await self._git.materialize(commit)
            entries = await self._git.list_files(commit)
            entry_by_path = {entry.path: entry for entry in entries}
            changes = await self._git.changed_files(base or "", commit)

            removed = {change.path for change in changes if change.status == "D"}
            removed.update(change.old_path for change in changes if change.old_path)
            targets = sorted(
                path
                for path in {change.path for change in changes} | retry
                if path not in removed and path in entry_by_path
            )
            removed = {path for path in removed if path not in targets}

            records: dict[str, IndexRecord] = {}
            workers: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
                "code": lambda: self._run_code(
                    entries=entries,
                    rules=rules,
                    targets=targets,
                    removed=removed,
                    full=base is None,
                ),
                "symbol": lambda: self._run_symbols(
                    project_id=project_id,
                    commit=commit,
                    root=root,
                    rules=rules,
                    targets=targets,
                    removed=removed,
                    full=base is None,
                ),
                "document": lambda: self._run_documents(
                    project_id=project_id,
                    commit=commit,
                    root=root,
                    rules=rules,
                    targets=targets,
                    removed=removed,
                    entry_by_path=entry_by_path,
                    full=base is None,
                ),
                "embedding": lambda: self._run_embeddings(
                    project_id=project_id,
                    commit=commit,
                    root=root,
                    rules=rules,
                    targets=targets,
                    removed=removed,
                    entry_by_path=entry_by_path,
                    full=base is None,
                ),
            }

            for index_type in INDEX_TYPES:
                previous = latest[index_type]
                record = await self._store.begin_index(
                    project_id=project_id,
                    index_type=index_type,
                    version=self._next_version(index_type, previous),
                    branch=branch,
                    commit_sha=commit,
                    attempt=self._next_attempt(previous),
                )
                try:
                    stats = {**(await workers[index_type]()), "rules_fingerprint": fingerprint}
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_MESSAGE_CHARS]
                    await self._store.finish_index(
                        index_id=record.id,
                        status="failed",
                        stats={
                            "mode": "full" if base is None else "incremental",
                            "rules_fingerprint": fingerprint,
                        },
                        error=error,
                    )
                    records[index_type] = replace(
                        record, status="failed", error_message=error, finished_at=datetime.now(UTC)
                    )
                    continue

                await self._store.finish_index(index_id=record.id, status="succeeded", stats=stats)
                records[index_type] = replace(
                    record, status="succeeded", stats=stats, finished_at=datetime.now(UTC)
                )

            return SyncResult(
                project_id=project_id,
                branch=branch,
                commit=commit,
                full=base is None,
                changed_files=len(targets) + len(removed),
                indexes=records,
            )

    # ------------------------------------------------------------------ 调度辅助
    @staticmethod
    def _ensure_not_running(latest: dict[str, IndexRecord | None]) -> None:
        for index_type, record in latest.items():
            if record is not None and record.status == "running":
                raise StateConflictError(
                    "项目索引正在运行，请稍后重试",
                    details={"index_type": index_type, "version": record.version},
                )

    @staticmethod
    def _base_commit(latest_code: IndexRecord | None, *, commit: str, full: bool) -> str | None:
        """增量基线：最近一次成功的 code 索引 Commit；全量或无成功记录时为 None。"""
        if full or latest_code is None or latest_code.status != "succeeded":
            return None
        return latest_code.commit_sha

    @staticmethod
    def _retry_paths(latest: dict[str, IndexRecord | None]) -> set[str]:
        """上次失败的文件：下次同步时重试。"""
        paths: set[str] = set()
        for record in latest.values():
            if record is None:
                continue
            for item in record.stats.get("failed_files") or []:
                if isinstance(item, dict) and isinstance(item.get("path"), str):
                    paths.add(item["path"])
        return paths

    @staticmethod
    def _next_version(index_type: str, previous: IndexRecord | None) -> str:
        version = f"{INDEX_VERSION_PREFIX[index_type]}_{datetime.now(UTC):%Y%m%d_%H%M%S}"
        if previous is not None and previous.version == version:
            version = f"{version}_r{previous.attempt + 1}"
        return version

    @staticmethod
    def _next_attempt(previous: IndexRecord | None) -> int:
        if previous is not None and previous.status == "failed":
            return previous.attempt + 1
        return 1

    # ------------------------------------------------------------------ 各类索引
    async def _run_code(
        self,
        *,
        entries: Sequence[TreeEntry],
        rules: PathRules,
        targets: Sequence[str],
        removed: set[str],
        full: bool,
    ) -> dict[str, Any]:
        """关键词检索直接作用于只读基线，code 索引只记录基线版本与范围统计。"""
        return {
            "mode": "full" if full else "incremental",
            "files_total": len(entries),
            "files_in_scope": sum(1 for entry in entries if rules.is_searchable(entry.path)),
            "changed": len(targets),
            "removed": len(removed),
            "failed_files": [],
        }

    async def _run_symbols(
        self,
        *,
        project_id: uuid.UUID,
        commit: str,
        root: Path,
        rules: PathRules,
        targets: Sequence[str],
        removed: set[str],
        full: bool,
    ) -> dict[str, Any]:
        if full:
            await self._store.clear_symbols(project_id=project_id)

        symbols_by_path: dict[str, list[SymbolDefinition]] = {}
        failed: list[dict[str, str]] = []
        out_of_scope: list[str] = []
        for path in targets:
            if not rules.is_searchable(path):
                out_of_scope.append(path)
                continue
            if not self._symbol_indexer.supports(path):
                continue
            analysis = await asyncio.to_thread(
                self._symbol_indexer.analyze, mirror_root=root, path=path
            )
            if analysis is None:
                failed.append({"path": path, "error": _UNREADABLE})
                continue
            symbols_by_path[path] = analysis.symbols

        await self._store.delete_symbols(project_id=project_id, paths=[*removed, *out_of_scope])
        await self._store.replace_symbols(
            project_id=project_id, commit_sha=commit, symbols_by_path=symbols_by_path
        )
        await self._store.advance_commit(project_id=project_id, commit_sha=commit)
        return {
            "mode": "full" if full else "incremental",
            "files": len(symbols_by_path),
            "symbols": sum(len(symbols) for symbols in symbols_by_path.values()),
            "removed": len(removed) + len(out_of_scope),
            "failed_files": failed,
        }

    async def _run_documents(
        self,
        *,
        project_id: uuid.UUID,
        commit: str,
        root: Path,
        rules: PathRules,
        targets: Sequence[str],
        removed: set[str],
        entry_by_path: dict[str, TreeEntry],
        full: bool,
    ) -> dict[str, Any]:
        documents = []
        failed: list[dict[str, str]] = []
        out_of_scope: list[str] = []
        for path in targets:
            entry = entry_by_path[path]
            if not rules.is_document_searchable(path):
                out_of_scope.append(path)
                continue
            document = await asyncio.to_thread(
                self._loader.load_document, mirror_root=root, entry=entry, commit_sha=commit
            )
            if document is None:
                failed.append({"path": path, "error": _UNREADABLE})
                continue
            documents.append(document)

        stale = [*removed, *out_of_scope]
        if full:
            stale.extend(
                record.path for record in await self._store.list_documents(project_id=project_id)
            )
        await self._store.delete_documents(project_id=project_id, paths=stale)
        await self._store.replace_documents(
            project_id=project_id,
            documents=documents,
            vector_status="indexed" if self._vector_enabled else "skipped",
        )
        await self._store.advance_commit(project_id=project_id, commit_sha=commit)
        return {
            "mode": "full" if full else "incremental",
            "files": len(documents),
            "chunks": sum(len(document.chunks) for document in documents),
            "removed": len(stale),
            "failed_files": failed,
        }

    async def _run_embeddings(
        self,
        *,
        project_id: uuid.UUID,
        commit: str,
        root: Path,
        rules: PathRules,
        targets: Sequence[str],
        removed: set[str],
        entry_by_path: dict[str, TreeEntry],
        full: bool,
    ) -> dict[str, Any]:
        chunks: list[Chunk] = []
        failed: list[dict[str, str]] = []
        files = 0
        for path in targets:
            entry = entry_by_path[path]
            if entry.size > self._loader.max_file_bytes:
                continue

            if rules.is_document_searchable(path):
                document = await asyncio.to_thread(
                    self._loader.load_document, mirror_root=root, entry=entry, commit_sha=commit
                )
                if document is None:
                    failed.append({"path": path, "error": _UNREADABLE})
                    continue
                chunks.extend(document.chunks)
                files += 1
            elif rules.is_searchable(path):
                text, symbols = await self._read_code(root, path)
                if text is None:
                    failed.append({"path": path, "error": _UNREADABLE})
                    continue
                chunks.extend(
                    chunk_code(path=path, text=text, blob_hash=entry.blob_hash, symbols=symbols)
                )
                files += 1

        if full:
            await self._vector_store.delete_project(project_id=project_id)
        else:
            await self._vector_store.delete_paths(project_id=project_id, paths=[*targets, *removed])
        embedded = await self._vector_store.upsert(project_id=project_id, chunks=chunks)
        return {
            "mode": "full" if full else "incremental",
            "enabled": self._vector_enabled,
            "files": files,
            "chunks": len(chunks),
            "embedded": embedded,
            "failed_files": failed,
        }

    async def _read_code(
        self, root: Path, path: str
    ) -> tuple[str | None, Sequence[SymbolDefinition]]:
        """读取代码文件文本与符号定义；不支持解析的语言按无符号切分。"""
        if self._symbol_indexer.supports(path):
            analysis = await asyncio.to_thread(
                self._symbol_indexer.analyze, mirror_root=root, path=path
            )
            if analysis is not None:
                return analysis.text, analysis.symbols
        text = await asyncio.to_thread(self._loader.read_text, root, path)
        return text, []
