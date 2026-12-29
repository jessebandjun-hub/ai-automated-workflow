"""Git 提供者协议与本地实现（docs/04 第 6 节）。

上下文引擎只依赖 GitProvider 协议：索引器、快照与工具网关都不直接接触 git 命令，
GitLab 适配器在本地实现之上补充远端元信息。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from services.context.repo_cache import (
    ChangedFile,
    CommitInfo,
    DiffResult,
    RepoCache,
    TreeEntry,
)


class GitProvider(Protocol):
    async def sync(self) -> None:
        """首次克隆或增量 fetch。"""
        ...

    async def materialize(self, commit: str) -> Path:
        """把只读基线检出到指定 Commit，返回基线目录。"""
        ...

    async def resolve_commit(self, ref: str) -> str: ...

    async def commit_exists(self, commit: str) -> bool: ...

    async def tree_hash(self, commit: str) -> str: ...

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool: ...

    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]: ...

    async def diff(
        self,
        *,
        base: str,
        head: str,
        path_globs: Sequence[str] = (),
        max_bytes: int = 2 * 1024 * 1024,
    ) -> DiffResult: ...

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]: ...

    async def list_files(self, commit: str) -> list[TreeEntry]: ...

    async def version(self) -> str: ...


class LocalGitProvider:
    """仅依赖本地 git 与仓库缓存的提供者。"""

    def __init__(self, cache: RepoCache) -> None:
        self._cache = cache

    @property
    def cache(self) -> RepoCache:
        return self._cache

    async def sync(self) -> None:
        await self._cache.ensure_bare()

    async def materialize(self, commit: str) -> Path:
        return await self._cache.materialize(commit)

    async def resolve_commit(self, ref: str) -> str:
        return await self._cache.resolve_commit(ref)

    async def commit_exists(self, commit: str) -> bool:
        return await self._cache.commit_exists(commit)

    async def tree_hash(self, commit: str) -> str:
        return await self._cache.tree_hash(commit)

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return await self._cache.is_ancestor(ancestor, descendant)

    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]:
        return await self._cache.log(
            ref=ref, max_count=max_count, since=since, until=until, path_globs=path_globs
        )

    async def diff(
        self,
        *,
        base: str,
        head: str,
        path_globs: Sequence[str] = (),
        max_bytes: int = 2 * 1024 * 1024,
    ) -> DiffResult:
        return await self._cache.diff(
            base=base, head=head, path_globs=path_globs, max_bytes=max_bytes
        )

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]:
        return await self._cache.changed_files(base, head)

    async def list_files(self, commit: str) -> list[TreeEntry]:
        return await self._cache.list_files(commit)

    async def version(self) -> str:
        return await self._cache.version()
