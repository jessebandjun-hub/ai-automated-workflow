"""项目管理请求/响应模型（docs/03 第 3.2 节）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProjectRegisterRequest(BaseModel):
    """注册项目：提交完整的 project.yaml，进入待审核。"""

    model_config = ConfigDict(extra="forbid")

    project_yaml: str = Field(min_length=1, description="project.yaml 原文")


class ProjectUpdateRequest(BaseModel):
    """更新项目配置：生成新版本，需重新审核。"""

    model_config = ConfigDict(extra="forbid")

    project_yaml: str = Field(min_length=1, description="project.yaml 原文")


class ProjectReviewRequest(BaseModel):
    """审核配置版本。"""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=1024)


class MemberCreateRequest(BaseModel):
    """添加项目成员与角色。"""

    model_config = ConfigDict(extra="forbid")

    external_id: str = Field(min_length=1, max_length=128, description="钉钉 unionid / userid")
    role: Literal["maintainer", "approver", "developer", "viewer"]
    name: str | None = Field(default=None, max_length=128)
    scopes: dict[str, Any] = Field(default_factory=dict)


class ProjectResponse(BaseModel):
    """项目详情：只包含已生效配置，凭证不落库也不返回。"""

    project_id: str
    name: str
    description: str | None = None
    repo_provider: str
    repository_url: str
    default_branch: str
    protected_branches: list[str] = Field(default_factory=list)
    tech_stack: dict[str, Any] = Field(default_factory=dict)
    commands: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    permissions: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, Any] = Field(default_factory=dict)
    privacy_level: str
    config_version: int
    config_status: str
    status: str
    pending_version: int | None = None
    # 当前调用者在该项目的角色（平台管理员不依赖项目角色，可能为空）
    roles: list[str] = Field(default_factory=list)


class ConfigVersionResponse(BaseModel):
    """配置版本与审核记录。"""

    version: int
    review_decision: str
    submitted_by: str | None = None
    reviewed_by: str | None = None
    review_comment: str | None = None
    created_at: datetime
    reviewed_at: datetime | None = None
    project_yaml: str
    config: dict[str, Any] = Field(default_factory=dict)


class MemberResponse(BaseModel):
    """项目成员。"""

    user_id: str
    external_id: str
    name: str
    email: str | None = None
    role: str
    scopes: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class SyncResponse(BaseModel):
    """Git 同步与索引更新受理结果。"""

    project_id: str
    sync_id: str
    branch: str
    commit: str
    full: bool
    changed_files: int
    index_status: str = "running"


class IndexStatusResponse(BaseModel):
    """单个索引的版本与状态。"""

    index_type: str
    version: str
    branch: str
    commit: str
    status: str
    attempt: int
    stats: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ContextStatusResponse(BaseModel):
    """上下文与索引状态。"""

    project_id: str
    branch: str
    indexes: list[IndexStatusResponse] = Field(default_factory=list)
    document_count: int = 0
    last_synced_at: datetime | None = None
    sync: dict[str, str] | None = None
