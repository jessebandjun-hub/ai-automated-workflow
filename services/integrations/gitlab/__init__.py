"""GitLab 集成：只读 API 客户端与 Git 提供者适配器。"""

from services.integrations.gitlab.adapter import (
    GitLabAdapter,
    RemoteInfo,
    build_git_provider,
    parse_project_path,
)
from services.integrations.gitlab.client import GitLabBranch, GitLabClient, GitLabProject

__all__ = [
    "GitLabAdapter",
    "GitLabBranch",
    "GitLabClient",
    "GitLabProject",
    "RemoteInfo",
    "build_git_provider",
    "parse_project_path",
]
