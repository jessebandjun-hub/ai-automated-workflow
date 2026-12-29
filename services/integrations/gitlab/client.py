"""GitLab API 客户端：只读元信息查询（docs/04 第 6 节）。

Token 只通过请求头发送，不写入日志与异常信息。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from packages.common.errors import NotFoundError, UpstreamError

_BRANCH_PAGE_SIZE = 100


@dataclass(frozen=True)
class GitLabBranch:
    name: str
    commit_sha: str
    protected: bool
    default: bool


@dataclass(frozen=True)
class GitLabProject:
    path_with_namespace: str
    default_branch: str
    visibility: str


def _to_branch(payload: dict[str, Any]) -> GitLabBranch:
    commit = payload.get("commit") or {}
    return GitLabBranch(
        name=str(payload.get("name", "")),
        commit_sha=str(commit.get("id", "")),
        protected=bool(payload.get("protected", False)),
        default=bool(payload.get("default", False)),
    )


class GitLabClient:
    """GitLab REST API v4 的只读客户端。"""

    def __init__(self, *, base_url: str, token: str, timeout: float = 10.0) -> None:
        self._client = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/api/v4",
            headers={"PRIVATE-TOKEN": token, "Accept": "application/json"},
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_project(self, project_path: str) -> GitLabProject:
        payload = await self._get(f"/projects/{quote(project_path, safe='')}")
        return GitLabProject(
            path_with_namespace=str(payload.get("path_with_namespace", project_path)),
            default_branch=str(payload.get("default_branch", "")),
            visibility=str(payload.get("visibility", "")),
        )

    async def get_branch(self, project_path: str, branch: str) -> GitLabBranch:
        payload = await self._get(
            f"/projects/{quote(project_path, safe='')}/repository/branches/{quote(branch, safe='')}"
        )
        return _to_branch(payload)

    async def list_branches(self, project_path: str) -> list[GitLabBranch]:
        payload = await self._get(
            f"/projects/{quote(project_path, safe='')}/repository/branches",
            params={"per_page": _BRANCH_PAGE_SIZE},
        )
        return [_to_branch(item) for item in payload]

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise UpstreamError(
                "GitLab 请求失败", details={"path": path, "error": type(exc).__name__}
            ) from exc

        if response.status_code == 404:
            raise NotFoundError("GitLab 资源不存在", details={"path": path})
        if response.status_code >= 400:
            raise UpstreamError(
                "GitLab 返回错误",
                details={"path": path, "status": response.status_code},
            )
        return response.json()
