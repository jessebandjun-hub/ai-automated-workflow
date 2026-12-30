"""上下文快照：生成、持久化、校验与失效判定（docs/01 第 6.4 节）。

版本锁定规则：快照记录基线分支、Commit、tree 哈希、文档 blob、索引版本与工具版本；
校验时基线 Commit 已变化或快照超过有效期即判定失效，失效快照不得继续用于分析或执行。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.errors import NotFoundError
from packages.db.models.task import TaskContext
from services.context.git_provider import GitProvider
from services.context.store import INDEX_TYPES, ContextStore

SNAPSHOT_ID_PREFIX = "snap_"
DEFAULT_TTL_HOURS = 72

# 失效原因
REASON_EXPIRED = "expired"
REASON_COMMIT_CHANGED = "baseline_commit_changed"


@dataclass(frozen=True)
class SnapshotDocument:
    path: str
    blob_hash: str


@dataclass(frozen=True)
class ContextSnapshot:
    snapshot_id: str
    project_id: uuid.UUID
    branch: str
    commit: str
    tree_hash: str
    # 只读基线由 git 检出并清理未跟踪文件，不存在未提交改动
    dirty: bool
    created_at: datetime
    documents: tuple[SnapshotDocument, ...] = ()
    index_versions: dict[str, str] = field(default_factory=dict)
    tool_versions: dict[str, str] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        """docs/01 第 6.4 节定义的快照 JSON 结构。"""
        return {
            "snapshot_id": self.snapshot_id,
            "project_id": str(self.project_id),
            "created_at": self.created_at.isoformat(),
            "git": {
                "branch": self.branch,
                "commit": self.commit,
                "tree_hash": self.tree_hash,
                "dirty": self.dirty,
            },
            "documents": [
                {"path": document.path, "blob": document.blob_hash} for document in self.documents
            ],
            "index": dict(self.index_versions),
            "tool_versions": dict(self.tool_versions),
        }


@dataclass(frozen=True)
class SnapshotValidation:
    valid: bool
    reason: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class SnapshotProvider(Protocol):
    async def get_snapshot(self, *, snapshot_id: str) -> ContextSnapshot | None: ...


def make_snapshot_id(
    *, project_id: uuid.UUID, branch: str, commit: str, tree_hash: str, created_at: datetime
) -> str:
    seed = "\x1f".join([str(project_id), branch, commit, tree_hash, created_at.isoformat()])
    return SNAPSHOT_ID_PREFIX + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def snapshot_uuid(snapshot_id: str) -> uuid.UUID:
    """task_contexts.snapshot_id 是 UUID 列，由快照字符串 ID 稳定派生。"""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"eda:{snapshot_id}")


async def build_snapshot(
    *,
    git: GitProvider,
    store: ContextStore,
    project_id: uuid.UUID,
    branch: str,
    commit: str | None = None,
    tool_versions: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> ContextSnapshot:
    """生成快照：锁定基线 Commit、tree 哈希、文档 blob 与索引版本。"""
    resolved = commit or await git.resolve_commit(branch)
    tree_hash = await git.tree_hash(resolved)
    documents = tuple(
        SnapshotDocument(path=record.path, blob_hash=record.blob_hash)
        for record in await store.list_documents(project_id=project_id)
    )

    index_versions: dict[str, str] = {}
    for index_type in INDEX_TYPES:
        record = await store.latest_index(project_id=project_id, index_type=index_type)
        if record is not None and record.status == "succeeded":
            index_versions[index_type] = record.version

    created_at = now or datetime.now(UTC)
    return ContextSnapshot(
        snapshot_id=make_snapshot_id(
            project_id=project_id,
            branch=branch,
            commit=resolved,
            tree_hash=tree_hash,
            created_at=created_at,
        ),
        project_id=project_id,
        branch=branch,
        commit=resolved,
        tree_hash=tree_hash,
        dirty=False,
        created_at=created_at,
        documents=documents,
        index_versions=index_versions,
        tool_versions=dict(tool_versions or {}),
    )


async def verify_snapshot(
    snapshot: ContextSnapshot,
    *,
    git: GitProvider,
    ttl_hours: int = DEFAULT_TTL_HOURS,
    now: datetime | None = None,
) -> SnapshotValidation:
    """校验快照是否仍然有效：有效期与基线 Commit 均未变化才算有效。

    基线取本地缓存中的分支引用；调用方需要最新远端状态时应先执行同步。
    """
    moment = now or datetime.now(UTC)
    if moment - snapshot.created_at > timedelta(hours=ttl_hours):
        return SnapshotValidation(
            valid=False,
            reason=REASON_EXPIRED,
            details={
                "created_at": snapshot.created_at.isoformat(),
                "ttl_hours": ttl_hours,
            },
        )

    try:
        current = await git.resolve_commit(snapshot.branch)
    except NotFoundError:
        current = None
    if current != snapshot.commit:
        return SnapshotValidation(
            valid=False,
            reason=REASON_COMMIT_CHANGED,
            details={
                "branch": snapshot.branch,
                "snapshot_commit": snapshot.commit,
                "current_commit": current,
            },
        )
    return SnapshotValidation(valid=True)


async def verify_index_versions(snapshot: ContextSnapshot, *, store: ContextStore) -> bool:
    """快照绑定的索引版本必须仍与项目最新成功的索引版本一致。"""
    for index_type in INDEX_TYPES:
        record = await store.latest_index(project_id=snapshot.project_id, index_type=index_type)
        current = record.version if record is not None and record.status == "succeeded" else None
        if snapshot.index_versions.get(index_type) != current:
            return False
    return True


class SqlSnapshotStore:
    """基于 task_contexts 的快照持久化与读取。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        stage: str,
        snapshot: ContextSnapshot,
        payload: dict[str, Any] | None = None,
    ) -> TaskContext:
        await self._session.execute(
            update(TaskContext)
            .where(
                TaskContext.task_id == task_id, TaskContext.stage == stage, TaskContext.is_current
            )
            .values(is_current=False)
        )
        data = snapshot.to_payload()
        row = TaskContext(
            task_id=task_id,
            task_version=task_version,
            snapshot_id=snapshot_uuid(snapshot.snapshot_id),
            stage=stage,
            git_context=data["git"],
            doc_versions=data["documents"],
            index_versions=data["index"],
            tool_versions=data["tool_versions"],
            payload={
                "snapshot_id": snapshot.snapshot_id,
                "project_id": data["project_id"],
                "created_at": data["created_at"],
                **(payload or {}),
            },
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def get_snapshot(self, *, snapshot_id: str) -> ContextSnapshot | None:
        row = (
            await self._session.execute(
                select(TaskContext)
                .where(TaskContext.snapshot_id == snapshot_uuid(snapshot_id))
                .order_by(TaskContext.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return snapshot_from_row(row)

    async def update_payload(
        self, *, task_id: uuid.UUID, task_version: int, snapshot_id: str, payload: Mapping[str, Any]
    ) -> bool:
        row = await self.current(task_id, task_version, snapshot_uuid(snapshot_id))
        if row is None:
            return False
        row.payload = {**(row.payload or {}), **dict(payload)}
        await self._session.flush()
        return True

    async def current(
        self, task_id: uuid.UUID, version: int, snapshot_id: uuid.UUID | None
    ) -> TaskContext | None:
        if snapshot_id is None:
            return None
        row: TaskContext | None = await self._session.scalar(
            select(TaskContext).where(
                TaskContext.task_id == task_id,
                TaskContext.task_version == version,
                TaskContext.snapshot_id == snapshot_id,
                TaskContext.stage == "analyzing",
            )
        )
        return row


def snapshot_from_row(row: TaskContext) -> ContextSnapshot | None:
    payload = row.payload or {}
    snapshot_id = payload.get("snapshot_id")
    project_id = payload.get("project_id")
    if not isinstance(snapshot_id, str) or not isinstance(project_id, str):
        return None

    created_raw = payload.get("created_at")
    created_at = (
        datetime.fromisoformat(created_raw) if isinstance(created_raw, str) else row.created_at
    )
    git_context = row.git_context or {}
    return ContextSnapshot(
        snapshot_id=snapshot_id,
        project_id=uuid.UUID(project_id),
        branch=str(git_context.get("branch", "")),
        commit=str(git_context.get("commit", "")),
        tree_hash=str(git_context.get("tree_hash", "")),
        dirty=bool(git_context.get("dirty", False)),
        created_at=created_at,
        documents=tuple(
            SnapshotDocument(path=str(item.get("path", "")), blob_hash=str(item.get("blob", "")))
            for item in row.doc_versions or []
        ),
        index_versions={str(key): str(value) for key, value in (row.index_versions or {}).items()},
        tool_versions={str(key): str(value) for key, value in (row.tool_versions or {}).items()},
    )
