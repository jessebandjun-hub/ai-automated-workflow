"""增量索引调度：全量/增量、版本管理、失败重试与并发保护。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from packages.common.errors import StateConflictError
from services.context.ast_parser import SymbolDefinition
from services.context.document_loader import DocumentLoader, LoadedDocument
from services.context.embeddings import NullVectorStore
from services.context.indexer import ContextIndexer
from services.context.repo_cache import ChangedFile, CommitInfo, DiffResult, TreeEntry
from services.context.store import INDEX_TYPES, DocumentRecord, IndexRecord
from services.context.symbol_index import SymbolIndexer
from services.project.ignore_rules import PathRules

PROJECT_ID = uuid.uuid4()
COMMIT_1 = "1" * 40
COMMIT_2 = "2" * 40


class FakeStore:
    """内存版 ContextStore：记录索引版本、符号与文档元数据。"""

    def __init__(self) -> None:
        self.records: list[IndexRecord] = []
        self.symbols: dict[str, list[SymbolDefinition]] = {}
        self.documents: dict[str, DocumentRecord] = {}
        self.symbol_commits: dict[str, str] = {}
        self.cleared_symbols = 0
        self.fail_documents = False

    async def latest_index(self, *, project_id: uuid.UUID, index_type: str) -> IndexRecord | None:
        for record in reversed(self.records):
            if record.project_id == project_id and record.index_type == index_type:
                return record
        return None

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
            attempt=attempt,
            started_at=datetime.now(UTC),
        )
        self.records.append(record)
        return record

    async def finish_index(
        self,
        *,
        index_id: uuid.UUID,
        status: str,
        stats: dict[str, object],
        error: str | None = None,
    ) -> None:
        for index, record in enumerate(self.records):
            if record.id == index_id:
                self.records[index] = replace(
                    record,
                    status=status,
                    stats=dict(stats),
                    error_message=error,
                    finished_at=datetime.now(UTC),
                )
                return
        raise AssertionError("索引记录不存在")

    async def replace_symbols(
        self,
        *,
        project_id: uuid.UUID,
        commit_sha: str,
        symbols_by_path: Mapping[str, Sequence[SymbolDefinition]],
    ) -> None:
        for path, symbols in symbols_by_path.items():
            self.symbols[path] = list(symbols)
            self.symbol_commits[path] = commit_sha

    async def delete_symbols(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        for path in paths:
            self.symbols.pop(path, None)
            self.symbol_commits.pop(path, None)

    async def clear_symbols(self, *, project_id: uuid.UUID) -> None:
        self.cleared_symbols += 1
        self.symbols.clear()
        self.symbol_commits.clear()

    async def advance_commit(self, *, project_id: uuid.UUID, commit_sha: str) -> None:
        for path in self.symbols:
            self.symbol_commits[path] = commit_sha
        self.documents = {
            path: replace(record, commit_sha=commit_sha) for path, record in self.documents.items()
        }

    async def find_symbols(
        self, *, project_id: uuid.UUID, commit_sha: str, name: str, limit: int
    ) -> list[SymbolDefinition]:
        return [
            symbol for symbols in self.symbols.values() for symbol in symbols if symbol.name == name
        ][:limit]

    async def replace_documents(
        self,
        *,
        project_id: uuid.UUID,
        documents: Sequence[LoadedDocument],
        vector_status: str,
    ) -> None:
        if self.fail_documents:
            raise RuntimeError("文档元数据写入失败")
        for document in documents:
            self.documents[document.path] = DocumentRecord(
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
        for path in paths:
            self.documents.pop(path, None)

    async def list_documents(self, *, project_id: uuid.UUID) -> list[DocumentRecord]:
        return list(self.documents.values())


class FakeGit:
    """最小 GitProvider：基线目录固定，变更列表由测试指定。"""

    def __init__(self, root: Path, commit: str, changes: Sequence[ChangedFile] = ()) -> None:
        self._root = root
        self._commit = commit
        self._changes = list(changes)
        self.synced = 0

    async def sync(self) -> None:
        self.synced += 1

    async def materialize(self, commit: str) -> Path:
        return self._root

    async def resolve_commit(self, ref: str) -> str:
        return self._commit

    async def commit_exists(self, commit: str) -> bool:
        return True

    async def tree_hash(self, commit: str) -> str:
        return "t" * 40

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return True

    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]:
        return []

    async def diff(
        self,
        *,
        base: str,
        head: str,
        path_globs: Sequence[str] = (),
        max_bytes: int = 2 * 1024 * 1024,
    ) -> DiffResult:
        return DiffResult(text="", truncated=False, size_bytes=0)

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]:
        if not base:
            return [
                ChangedFile(status="A", path=entry.path) for entry in await self.list_files(head)
            ]
        return list(self._changes)

    async def list_files(self, commit: str) -> list[TreeEntry]:
        entries: list[TreeEntry] = []
        for path in sorted(self._root.rglob("*")):
            if path.is_file():
                relative = path.relative_to(self._root).as_posix()
                entries.append(
                    TreeEntry(path=relative, blob_hash=f"blob-{relative}", size=path.stat().st_size)
                )
        return entries

    async def version(self) -> str:
        return "git fake"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "def handler(event):\n    return event\n", encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# 指南\n\n正文\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("module.exports = 1\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def rules() -> PathRules:
    return PathRules(code_include=["src/**"], documents=["docs/**/*.md"], ignore=["node_modules"])


def _indexer(store: FakeStore, git: FakeGit) -> ContextIndexer:
    loader = DocumentLoader()
    return ContextIndexer(
        git=git,
        store=store,
        vector_store=NullVectorStore(),
        loader=loader,
        symbol_indexer=SymbolIndexer(loader=loader),
    )


async def test_full_build_indexes_all_dimensions(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    git = FakeGit(root, COMMIT_1)
    result = await _indexer(store, git).sync(project_id=PROJECT_ID, branch="develop", rules=rules)

    assert git.synced == 1
    assert result.full is True
    assert result.commit == COMMIT_1
    assert result.failed_types == []
    assert set(result.indexes) == set(INDEX_TYPES)
    assert all(record.status == "succeeded" for record in result.indexes.values())
    assert all(
        record.version.startswith(("idx_", "sym_", "doc_", "emb_"))
        for record in result.indexes.values()
    )

    # ignore 目录不入索引；符号与文档元数据落库
    assert "src/app.py" in store.symbols
    assert not any(path.startswith("node_modules") for path in store.symbols)
    assert set(store.documents) == {"docs/guide.md"}
    assert store.documents["docs/guide.md"].vector_status == "skipped"


async def test_incremental_build_only_touches_changed_files(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    await _indexer(store, FakeGit(root, COMMIT_1)).build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules
    )
    first_versions = {record.index_type: record.version for record in store.records}

    git = FakeGit(root, COMMIT_2, changes=[ChangedFile(status="M", path="src/app.py")])
    result = await _indexer(store, git).build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_2, rules=rules
    )

    assert result.full is False
    assert result.changed_files == 1
    assert result.indexes["code"].commit_sha == COMMIT_2
    assert store.symbol_commits["src/app.py"] == COMMIT_2
    assert store.documents["docs/guide.md"].commit_sha == COMMIT_2
    # 索引版本随 Commit 变化
    assert {record.index_type: record.version for record in store.records[4:]} != first_versions


async def test_unchanged_commit_produces_no_new_version(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    indexer = _indexer(store, FakeGit(root, COMMIT_1))
    await indexer.build(project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules)
    record_count = len(store.records)

    result = await indexer.build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules
    )

    assert len(store.records) == record_count
    assert result.changed_files == 0
    assert set(result.indexes) == set(INDEX_TYPES)


async def test_rules_change_at_same_commit_rebuilds_index(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    indexer = _indexer(store, FakeGit(root, COMMIT_1))
    await indexer.build(project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules)
    record_count = len(store.records)

    changed = PathRules(
        code_include=["src/**", "lib/**"],
        documents=["docs/**/*.md"],
        ignore=["node_modules"],
    )
    result = await indexer.build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=changed
    )

    # Commit 未变但索引范围变化：必须全量重建，避免快照引用旧范围索引
    assert result.full is True
    assert len(store.records) == record_count + len(INDEX_TYPES)
    assert all(record.status == "succeeded" for record in store.records[record_count:])
    assert all(record.stats["rules_fingerprint"] for record in store.records[record_count:])
    assert all(record.stats["mode"] == "full" for record in store.records[record_count:])


async def test_removed_files_are_dropped_from_index(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    await _indexer(store, FakeGit(root, COMMIT_1)).build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules
    )
    (root / "src" / "app.py").unlink()

    git = FakeGit(root, COMMIT_2, changes=[ChangedFile(status="D", path="src/app.py")])
    result = await _indexer(store, git).build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_2, rules=rules
    )

    assert result.changed_files == 1
    assert "src/app.py" not in store.symbols


async def test_failed_index_is_retried_on_next_sync(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    store.fail_documents = True
    indexer = _indexer(store, FakeGit(root, COMMIT_1))

    failed = await indexer.build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules
    )
    assert failed.failed_types == ["document"]
    assert failed.indexes["document"].error_message is not None

    store.fail_documents = False
    retried = await indexer.build(
        project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules
    )

    # 整体失败的索引无法只靠变更文件恢复：按全量重跑并递增尝试次数
    assert retried.full is True
    assert retried.failed_types == []
    assert retried.indexes["document"].attempt == 2
    assert set(store.documents) == {"docs/guide.md"}


async def test_running_index_blocks_new_build(root: Path, rules: PathRules) -> None:
    store = FakeStore()
    indexer = _indexer(store, FakeGit(root, COMMIT_1))
    await indexer.build(project_id=PROJECT_ID, branch="develop", commit=COMMIT_1, rules=rules)

    store.records.append(
        replace(store.records[-1], id=uuid.uuid4(), index_type="embedding", status="running")
    )
    with pytest.raises(StateConflictError):
        await indexer.build(project_id=PROJECT_ID, branch="develop", commit=COMMIT_2, rules=rules)
