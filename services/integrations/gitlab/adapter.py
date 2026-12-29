"""GitLab 适配器：本地 git 缓存 + GitLab 远端元信息（docs/04 第 6 节）。

未配置 GitLab 地址或 Token 时降级为仅本地 git：同步、检出、提交与文件元信息都来自
bare 仓库缓存，远端分支元信息不可用（describe_remote 返回 None）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from packages.common.config import Settings
from packages.common.errors import InvalidArgumentError
from services.context.git_provider import LocalGitProvider
from services.context.repo_cache import ChangedFile, CommitInfo, DiffResult, RepoCache, TreeEntry
from services.integrations.gitlab.client import GitLabClient


def parse_project_path(repository_url: str) -> str:
    """从仓库地址解析 GitLab 项目路径（group/project），兼容 scp 与 URL 两种形式。"""
    text = repository_url.strip()
    if text.endswith(".git"):
        text = text[: -len(".git")]

    if "://" in text:
        path = urlsplit(text).path
    elif ":" in text:
        path = text.split(":", 1)[1]
    else:
        path = text

    project_path = path.strip("/")
    if not project_path or ".." in project_path.split("/"):
        raise InvalidArgumentError(
            "无法从仓库地址解析项目路径", details={"repository_url": repository_url}
        )
    return project_path


@dataclass(frozen=True)
class RemoteInfo:
    """远端分支元信息。"""

    project_path: str
    default_branch: str
    branches: tuple[str, ...]
    head_commit: str | None


class GitLabAdapter:
    """GitProvider 实现：Git 操作走本地缓存，远端元信息走 GitLab API。"""

    def __init__(
        self,
        *,
        local: LocalGitProvider,
        client: GitLabClient | None,
        project_path: str,
    ) -> None:
        self._local = local
        self._client = client
        self._project_path = project_path

    @property
    def degraded(self) -> bool:
        """未配置 GitLab 凭证时为 True，仅使用本地 git。"""
        return self._client is None

    @property
    def project_path(self) -> str:
        return self._project_path

    async def describe_remote(self, *, branch: str | None = None) -> RemoteInfo | None:
        """查询远端项目与分支元信息；降级模式下返回 None。"""
        if self._client is None:
            return None
        project = await self._client.get_project(self._project_path)
        branches = await self._client.list_branches(self._project_path)
        head_commit: str | None = None
        target = branch or project.default_branch
        if target:
            for item in branches:
                if item.name == target:
                    head_commit = item.commit_sha
                    break
        return RemoteInfo(
            project_path=project.path_with_namespace,
            default_branch=project.default_branch,
            branches=tuple(item.name for item in branches),
            head_commit=head_commit,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    # ------------------------------------------------------------ GitProvider
    async def sync(self) -> None:
        await self._local.sync()

    async def materialize(self, commit: str) -> Path:
        return await self._local.materialize(commit)

    async def resolve_commit(self, ref: str) -> str:
        return await self._local.resolve_commit(ref)

    async def commit_exists(self, commit: str) -> bool:
        return await self._local.commit_exists(commit)

    async def tree_hash(self, commit: str) -> str:
        return await self._local.tree_hash(commit)

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return await self._local.is_ancestor(ancestor, descendant)

    async def log(
        self,
        *,
        ref: str,
        max_count: int,
        since: str | None = None,
        until: str | None = None,
        path_globs: Sequence[str] = (),
    ) -> list[CommitInfo]:
        return await self._local.log(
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
        return await self._local.diff(
            base=base, head=head, path_globs=path_globs, max_bytes=max_bytes
        )

    async def changed_files(self, base: str, head: str) -> list[ChangedFile]:
        return await self._local.changed_files(base, head)

    async def list_files(self, commit: str) -> list[TreeEntry]:
        return await self._local.list_files(commit)

    async def version(self) -> str:
        return await self._local.version()


def build_git_provider(
    *, project_key: str, repository_url: str, settings: Settings
) -> GitLabAdapter:
    """按项目与全局配置构造 GitLab 适配器。"""
    cache = RepoCache(
        project_key=project_key,
        repository_url=repository_url,
        cache_root=Path(settings.repo_cache_dir),
        mirror_root=Path(settings.project_mirror_dir),
        git_bin=settings.git_bin,
        username=settings.git_username,
        token=settings.git_token.get_secret_value(),
    )
    token = settings.gitlab_token.get_secret_value()
    client = (
        GitLabClient(base_url=settings.gitlab_url, token=token)
        if settings.gitlab_url and token
        else None
    )
    return GitLabAdapter(
        local=LocalGitProvider(cache),
        client=client,
        project_path=parse_project_path(repository_url),
    )
