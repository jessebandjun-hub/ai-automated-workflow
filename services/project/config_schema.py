"""project.yaml 配置规范（docs/01 第 6.2 节）。

配置是项目唯一配置来源：注册与更新时做 Schema 校验、命令白名单校验与路径规则校验，
任何字段变更都必须重新审核后才生效。
"""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from packages.common.errors import InvalidArgumentError
from services.project.command_whitelist import validate_commands
from services.project.ignore_rules import validate_patterns

PROJECT_KEY_PATTERN = re.compile(r"^[a-z0-9-]{3,64}$")


class ProjectSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="全局唯一项目标识，对应 projects.project_key")
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not PROJECT_KEY_PATTERN.fullmatch(value):
            raise ValueError("项目 id 必须匹配 [a-z0-9-]{3,64}")
        return value


class RepositorySection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["gitlab"] = "gitlab"
    url: str = Field(min_length=1, max_length=1024)
    default_branch: str = Field(min_length=1, max_length=128)
    protected_branches: list[str] = Field(default_factory=lambda: ["main", "master"])

    @field_validator("url")
    @classmethod
    def _reject_embedded_credentials(cls, value: str) -> str:
        # 凭证只能由密钥管理服务按项目注入，不允许写进配置文件
        parsed = urlsplit(value)
        if parsed.password:
            raise ValueError("仓库地址不得内嵌凭证")
        return value

    @field_validator("protected_branches")
    @classmethod
    def _validate_branches(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("protected_branches 至少保留一个受保护分支")
        return value


class RuntimeSection(BaseModel):
    # 技术栈字段随项目变化，未知键原样保留进 tech_stack
    model_config = ConfigDict(extra="allow")

    language: str | None = None
    framework: str | None = None
    package_manager: str | None = None
    node_version: str | None = None


class ContextSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    documents: list[str] = Field(default_factory=list)
    code_include: list[str] = Field(default_factory=list)
    ignore: list[str] = Field(default_factory=list)

    @field_validator("documents", "code_include", "ignore")
    @classmethod
    def _validate_patterns(cls, value: list[str], info: ValidationInfo) -> list[str]:
        return validate_patterns(value, field=f"context.{info.field_name}")


class PermissionsSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_read: bool = True
    allow_write: bool = False
    allow_merge: bool = False
    allow_deploy: bool = False

    @field_validator("allow_write", "allow_merge", "allow_deploy")
    @classmethod
    def _phase_one_read_only(cls, value: bool, info: ValidationInfo) -> bool:
        # 一期范围只做分析 + 方案审批，写能力在架构上预留、配置上不开放
        if value:
            raise ValueError(f"一期固定 {info.field_name}=false")
        return value


class OwnersSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    maintainers: list[str] = Field(default_factory=list)
    approvers: list[str] = Field(default_factory=list)

    @field_validator("maintainers", "approvers")
    @classmethod
    def _validate_ids(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or not item.strip():
                raise ValueError("成员标识不能为空")
        return value


class LimitsSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_task_concurrency: int = Field(default=3, ge=1, le=50)
    max_token_budget: int = Field(default=200_000, ge=1_000)


class ProjectConfig(BaseModel):
    """project.yaml 的完整结构。"""

    model_config = ConfigDict(extra="forbid")

    project: ProjectSection
    repository: RepositorySection
    runtime: RuntimeSection = Field(default_factory=RuntimeSection)
    commands: dict[str, str] = Field(default_factory=dict)
    context: ContextSection = Field(default_factory=ContextSection)
    permissions: PermissionsSection = Field(default_factory=PermissionsSection)
    owners: OwnersSection = Field(default_factory=OwnersSection)
    limits: LimitsSection = Field(default_factory=LimitsSection)
    # 代码是否允许出网（Q-07）：standard 允许，no_egress 禁止
    privacy_level: Literal["standard", "no_egress"] = "standard"

    @field_validator("commands")
    @classmethod
    def _validate_commands(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_commands(value)

    def to_project_fields(self) -> dict[str, Any]:
        """映射为 projects 表的列值。"""
        return {
            "project_key": self.project.id,
            "name": self.project.name,
            "description": self.project.description,
            "repo_provider": self.repository.provider,
            "repository_url": self.repository.url,
            "default_branch": self.repository.default_branch,
            "protected_branches": list(self.repository.protected_branches),
            "tech_stack": self.runtime.model_dump(exclude_none=True),
            "commands": dict(self.commands),
            "context_config": self.context.model_dump(),
            "permissions": self.permissions.model_dump(),
            "limits": self.limits.model_dump(),
            "privacy_level": self.privacy_level,
        }

    def owner_ids(self) -> dict[str, list[str]]:
        return {
            "maintainer": list(self.owners.maintainers),
            "approver": list(self.owners.approvers),
        }


def parse_project_yaml(text: str) -> ProjectConfig:
    """解析并校验 project.yaml 文本；失败统一抛出 InvalidArgumentError。"""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise InvalidArgumentError(
            "project.yaml 不是合法的 YAML", details={"reason": str(exc)}
        ) from exc

    if not isinstance(raw, dict):
        raise InvalidArgumentError(
            "project.yaml 顶层必须是映射", details={"type": type(raw).__name__}
        )

    try:
        return ProjectConfig.model_validate(raw)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "project.yaml 校验失败",
            details={
                "errors": [
                    {
                        "loc": ".".join(str(part) for part in error["loc"]),
                        "msg": error["msg"],
                    }
                    for error in exc.errors()
                ]
            },
        ) from exc
