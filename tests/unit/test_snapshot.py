"""上下文快照：生成、版本锁定与失效判定。"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from packages.common.errors import NotFoundError
from services.context.snapshot import (
    REASON_COMMIT_CHANGED,
    REASON_EXPIRED,
    build_snapshot,
    make_snapshot_id,
    snapshot_uuid,
    verify_index_versions,
    verify_snapshot,
)
from services.context.store import DocumentRecord, IndexRecord

PROJECT_ID = uuid.uuid4()
COMMIT = "c" * 40
TREE = "d" * 40


class FakeStore:
    def __init__(self, *, index_status: str = "succeeded") -> None:
        self._index_status = index_status

    async def list_documents(self, *, project_id: uuid.UUID) -> list[DocumentRecord]:
        return [
            DocumentRecord(
                path="docs/guide.md",
                title="指南",
                doc_type="markdown",
                blob_hash="blob-1",
                commit_sha=COMMIT,
                chunk_count=2,
                vector_status="skipped",
                indexed_at=None,
            )
        ]

    async def latest_index(self, *, project_id: uuid.UUID, index_type: str) -> IndexRecord | None:
        return IndexRecord(
            id=uuid.uuid4(),
            project_id=project_id,
            index_type=index_type,
            version=f"{index_type}_20261229_095500",
            branch="develop",
            commit_sha=COMMIT,
            status=self._index_status,
        )


class FakeGit:
    def __init__(self, *, commit: str = COMMIT, missing_branch: bool = False) -> None:
        self._commit = commit
        self._missing_branch = missing_branch

    async def resolve_commit(self, ref: str) -> str:
        if self._missing_branch:
            raise NotFoundError("分支不存在")
        return self._commit

    async def tree_hash(self, commit: str) -> str:
        return TREE


async def test_build_snapshot_locks_versions() -> None:
    now = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    snapshot = await build_snapshot(
        git=FakeGit(),
        store=FakeStore(),
        project_id=PROJECT_ID,
        branch="develop",
        tool_versions={"git": "2.43.0", "ripgrep": "14.1.0"},
        now=now,
    )

    assert snapshot.snapshot_id.startswith("snap_")
    assert snapshot.project_id == PROJECT_ID
    assert snapshot.branch == "develop"
    assert snapshot.commit == COMMIT
    assert snapshot.tree_hash == TREE
    assert snapshot.dirty is False
    assert snapshot.created_at == now
    assert [document.path for document in snapshot.documents] == ["docs/guide.md"]
    assert snapshot.index_versions["code"] == "code_20261229_095500"
    assert snapshot.tool_versions == {"git": "2.43.0", "ripgrep": "14.1.0"}

    payload = snapshot.to_payload()
    assert payload["git"] == {
        "branch": "develop",
        "commit": COMMIT,
        "tree_hash": TREE,
        "dirty": False,
    }
    assert payload["documents"] == [{"path": "docs/guide.md", "blob": "blob-1"}]
    assert payload["index"]["symbol"] == "symbol_20261229_095500"


async def test_snapshot_skips_unsucceeded_index_versions() -> None:
    snapshot = await build_snapshot(
        git=FakeGit(),
        store=FakeStore(index_status="failed"),
        project_id=PROJECT_ID,
        branch="develop",
    )
    assert snapshot.index_versions == {}


def test_snapshot_id_and_uuid_are_stable() -> None:
    created_at = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    first = make_snapshot_id(
        project_id=PROJECT_ID,
        branch="develop",
        commit=COMMIT,
        tree_hash=TREE,
        created_at=created_at,
    )
    second = make_snapshot_id(
        project_id=PROJECT_ID,
        branch="develop",
        commit=COMMIT,
        tree_hash=TREE,
        created_at=created_at,
    )
    assert first == second
    assert snapshot_uuid(first) == snapshot_uuid(second)


async def test_verify_snapshot_valid_within_ttl() -> None:
    created_at = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    snapshot = await build_snapshot(
        git=FakeGit(), store=FakeStore(), project_id=PROJECT_ID, branch="develop", now=created_at
    )

    validation = await verify_snapshot(
        snapshot, git=FakeGit(), ttl_hours=72, now=created_at + timedelta(hours=1)
    )
    assert validation.valid is True
    assert validation.reason is None


async def test_verify_snapshot_detects_expiry() -> None:
    created_at = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    snapshot = await build_snapshot(
        git=FakeGit(), store=FakeStore(), project_id=PROJECT_ID, branch="develop", now=created_at
    )

    validation = await verify_snapshot(
        snapshot, git=FakeGit(), ttl_hours=72, now=created_at + timedelta(hours=73)
    )
    assert validation.valid is False
    assert validation.reason == REASON_EXPIRED


async def test_verify_index_versions_detects_reindex() -> None:
    snapshot = await build_snapshot(
        git=FakeGit(), store=FakeStore(), project_id=PROJECT_ID, branch="develop"
    )
    assert await verify_index_versions(snapshot, store=FakeStore()) is True

    class ReindexedStore(FakeStore):
        async def latest_index(
            self, *, project_id: uuid.UUID, index_type: str
        ) -> IndexRecord | None:
            record = await super().latest_index(project_id=project_id, index_type=index_type)
            if record is None or index_type != "document":
                return record
            return replace(record, version=f"{record.version}_r2")

    assert await verify_index_versions(snapshot, store=ReindexedStore()) is False


@pytest.mark.parametrize("missing_branch", [False, True])
async def test_verify_snapshot_detects_baseline_commit_change(missing_branch: bool) -> None:
    created_at = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    snapshot = await build_snapshot(
        git=FakeGit(), store=FakeStore(), project_id=PROJECT_ID, branch="develop", now=created_at
    )

    git = FakeGit(commit="e" * 40, missing_branch=missing_branch)
    validation = await verify_snapshot(snapshot, git=git, ttl_hours=72, now=created_at)

    assert validation.valid is False
    assert validation.reason == REASON_COMMIT_CHANGED
    assert validation.details["snapshot_commit"] == COMMIT
