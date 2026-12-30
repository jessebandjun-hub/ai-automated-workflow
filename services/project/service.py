"""项目生命周期：注册、配置版本化与审核、成员与可见性（docs/01 第 6.2 节，docs/03 第 3.2 节）。

配置是项目唯一配置来源：注册与更新只写入 `project_config_versions`，审核通过后才把该版本
应用到 `projects` 行。未审核的配置不生效，工具网关与索引只读已生效配置（D-11）。
凭证不写入配置，也不落库，由密钥管理服务按项目注入。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.errors import InvalidArgumentError, NotFoundError, StateConflictError
from packages.db.models.context import ProjectConfigVersion
from packages.db.models.project import Project, ProjectMember
from packages.db.models.user import User
from packages.permissions.roles import ProjectRole
from services.project.config_schema import ProjectConfig, parse_project_yaml

# projects.config_status：待审核 / 已生效 / 已停用（docs/03 第 2.1 节）
CONFIG_STATUS_PENDING = "pending_review"
CONFIG_STATUS_ACTIVE = "active"
CONFIG_STATUS_DISABLED = "disabled"

# projects.status
PROJECT_STATUS_ACTIVE = "active"
PROJECT_STATUS_DISABLED = "disabled"

# project_config_versions.review_decision
DECISION_PENDING = "pending"
DECISION_APPROVED = "approved"
DECISION_REJECTED = "rejected"

ReviewDecision = Literal["approve", "reject"]


@dataclass(frozen=True)
class ProjectInfo:
    """项目已生效配置的只读视图；工具网关、索引与检索都只依赖该结构。"""

    id: uuid.UUID
    project_key: str
    name: str
    description: str | None
    repo_provider: str
    repository_url: str
    default_branch: str
    protected_branches: tuple[str, ...]
    tech_stack: dict[str, Any]
    commands: dict[str, Any]
    context_config: dict[str, Any]
    permissions: dict[str, Any]
    limits: dict[str, Any]
    privacy_level: str
    config_version: int
    config_status: str
    status: str
    created_by: str | None = None


@dataclass(frozen=True)
class ConfigVersionInfo:
    """配置版本与审核记录。"""

    version: int
    config: dict[str, Any]
    raw_yaml: str
    submitted_by: str | None
    review_decision: str
    reviewed_by: str | None
    review_comment: str | None
    created_at: datetime
    reviewed_at: datetime | None


@dataclass(frozen=True)
class MemberInfo:
    """项目成员及其角色。"""

    user_id: uuid.UUID
    external_id: str
    name: str
    email: str | None
    role: str
    scopes: dict[str, Any]
    created_at: datetime


class ProjectDirectory(Protocol):
    """项目目录：工具网关按 project_key 解析项目。"""

    async def get(self, *, project_key: str) -> ProjectInfo | None: ...

    async def list(self, *, active_only: bool = True) -> list[ProjectInfo]: ...


def _to_info(row: Project) -> ProjectInfo:
    return ProjectInfo(
        id=row.id,
        project_key=row.project_key,
        name=row.name,
        description=row.description,
        repo_provider=row.repo_provider,
        repository_url=row.repository_url,
        default_branch=row.default_branch,
        protected_branches=tuple(str(item) for item in row.protected_branches or []),
        tech_stack=dict(row.tech_stack or {}),
        commands=dict(row.commands or {}),
        context_config=dict(row.context_config or {}),
        permissions=dict(row.permissions or {}),
        limits=dict(row.limits or {}),
        privacy_level=row.privacy_level,
        config_version=row.config_version,
        config_status=row.config_status,
        status=row.status,
        created_by=row.created_by,
    )


def _to_version(row: ProjectConfigVersion) -> ConfigVersionInfo:
    return ConfigVersionInfo(
        version=row.version,
        config=dict(row.config or {}),
        raw_yaml=row.raw_yaml,
        submitted_by=row.submitted_by,
        review_decision=row.review_decision,
        reviewed_by=row.reviewed_by,
        review_comment=row.review_comment,
        created_at=row.created_at,
        reviewed_at=row.reviewed_at,
    )


def _to_member(member: ProjectMember, user: User) -> MemberInfo:
    return MemberInfo(
        user_id=user.id,
        external_id=user.external_id,
        name=user.name,
        email=user.email,
        role=member.role,
        scopes=dict(member.scopes or {}),
        created_at=member.created_at,
    )


class SqlProjectDirectory:
    """基于 PostgreSQL 的项目目录实现。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, project_key: str) -> ProjectInfo | None:
        row = (
            await self._session.execute(select(Project).where(Project.project_key == project_key))
        ).scalar_one_or_none()
        return _to_info(row) if row is not None else None

    async def list(self, *, active_only: bool = True) -> list[ProjectInfo]:
        statement = select(Project).order_by(Project.project_key)
        if active_only:
            statement = statement.where(
                Project.status == PROJECT_STATUS_ACTIVE,
                Project.config_status == CONFIG_STATUS_ACTIVE,
            )
        rows = (await self._session.execute(statement)).scalars().all()
        return [_to_info(row) for row in rows]


class ProjectService:
    """项目注册、配置版本审核、成员与可见性。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------ 查询
    async def get_project(self, project_key: str) -> ProjectInfo:
        return _to_info(await self._require_project(project_key))

    async def list_projects(
        self,
        *,
        external_id: str,
        is_platform_admin: bool,
        status: str | None = None,
        keyword: str | None = None,
    ) -> list[ProjectInfo]:
        """项目列表：平台管理员看全部，其余用户只看自己参与的项目。"""
        statement = select(Project).order_by(Project.project_key)
        if not is_platform_admin:
            # 成员可见，提交注册者也可在审核前看到自己的申请
            statement = (
                statement.outerjoin(ProjectMember, ProjectMember.project_id == Project.id)
                .outerjoin(User, User.id == ProjectMember.user_id)
                .where(
                    or_(
                        User.external_id == external_id,
                        Project.created_by == external_id,
                    )
                )
            )
        if status:
            statement = statement.where(
                or_(Project.status == status, Project.config_status == status)
            )
        if keyword and keyword.strip():
            pattern = f"%{keyword.strip()}%"
            statement = statement.where(
                or_(Project.project_key.ilike(pattern), Project.name.ilike(pattern))
            )

        rows = (await self._session.execute(statement)).scalars().all()
        # 同一用户可能持有多个角色，按项目去重
        unique: dict[uuid.UUID, ProjectInfo] = {}
        for row in rows:
            unique.setdefault(row.id, _to_info(row))
        return list(unique.values())

    async def list_config_versions(self, project_key: str) -> list[ConfigVersionInfo]:
        project = await self._require_project(project_key)
        rows = (
            await self._session.execute(
                select(ProjectConfigVersion)
                .where(ProjectConfigVersion.project_id == project.id)
                .order_by(ProjectConfigVersion.version.desc())
            )
        ).scalars()
        return [_to_version(row) for row in rows]

    async def pending_version(self, project_key: str) -> ConfigVersionInfo | None:
        """当前待审核的配置版本；没有则返回 None。"""
        project = await self._require_project(project_key)
        row = await self._pending_version(project.id)
        return _to_version(row) if row is not None else None

    async def roles_for(self, *, project_key: str, external_id: str) -> set[ProjectRole]:
        """用户在项目内的角色集合；非成员返回空集合。"""
        project = await self._require_project(project_key)
        rows = (
            await self._session.execute(
                select(ProjectMember.role)
                .join(User, User.id == ProjectMember.user_id)
                .where(
                    ProjectMember.project_id == project.id,
                    User.external_id == external_id,
                )
            )
        ).scalars()
        roles: set[ProjectRole] = set()
        for role in rows:
            try:
                roles.add(ProjectRole(role))
            except ValueError:
                continue
        return roles

    async def roles_by_project_key(self, *, external_id: str) -> dict[str, set[ProjectRole]]:
        """用户在全部可见项目中的角色，按 project_key 索引（列表页一次性查询）。"""
        rows = (
            await self._session.execute(
                select(Project.project_key, ProjectMember.role)
                .join(ProjectMember, ProjectMember.project_id == Project.id)
                .join(User, User.id == ProjectMember.user_id)
                .where(User.external_id == external_id)
            )
        ).all()
        result: dict[str, set[ProjectRole]] = {}
        for project_key, role in rows:
            try:
                result.setdefault(project_key, set()).add(ProjectRole(role))
            except ValueError:
                continue
        return result

    # ------------------------------------------------------------------ 注册与更新
    async def register(self, *, raw_yaml: str, submitted_by: str) -> ProjectInfo:
        """注册项目：写入待审核的 v1 配置，审核通过前不生效。"""
        config = parse_project_yaml(raw_yaml)
        project_key = config.project.id
        existing = (
            await self._session.execute(
                select(Project.id).where(Project.project_key == project_key)
            )
        ).first()
        if existing is not None:
            raise StateConflictError("项目已注册", details={"project_key": project_key})

        project = Project(
            **config.to_project_fields(),
            config_version=1,
            config_status=CONFIG_STATUS_PENDING,
            status=PROJECT_STATUS_ACTIVE,
            created_by=submitted_by,
        )
        self._session.add(project)
        await self._session.flush()

        self._session.add(
            ProjectConfigVersion(
                project_id=project.id,
                version=1,
                config=config.model_dump(mode="json"),
                raw_yaml=raw_yaml,
                submitted_by=submitted_by,
                review_decision=DECISION_PENDING,
            )
        )
        await self._session.flush()
        return _to_info(project)

    async def submit_update(
        self, *, project_key: str, raw_yaml: str, submitted_by: str
    ) -> ConfigVersionInfo:
        """提交配置变更：生成新版本待审核，审核通过前不改动已生效配置。"""
        project = await self._require_project(project_key)
        config = parse_project_yaml(raw_yaml)
        if config.project.id != project.project_key:
            raise InvalidArgumentError(
                "配置中的项目 id 与项目不一致",
                details={"project_key": project.project_key, "config_id": config.project.id},
            )

        pending = await self._pending_version(project.id)
        if pending is not None:
            raise StateConflictError(
                "已有待审核的配置版本",
                details={"project_key": project_key, "version": pending.version},
            )

        latest = (
            await self._session.execute(
                select(ProjectConfigVersion.version)
                .where(ProjectConfigVersion.project_id == project.id)
                .order_by(ProjectConfigVersion.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        row = ProjectConfigVersion(
            project_id=project.id,
            version=(latest or 0) + 1,
            config=config.model_dump(mode="json"),
            raw_yaml=raw_yaml,
            submitted_by=submitted_by,
            review_decision=DECISION_PENDING,
        )
        self._session.add(row)
        await self._session.flush()
        # created_at 为服务端默认值，刷新后才有值可返回
        await self._session.refresh(row)
        return _to_version(row)

    async def review(
        self,
        *,
        project_key: str,
        version: int,
        decision: ReviewDecision,
        reviewer: str,
        comment: str | None = None,
    ) -> ProjectInfo:
        """审核配置版本：通过即应用到 projects 行并生效；驳回不影响已生效配置。"""
        project = await self._require_project(project_key)
        row = (
            await self._session.execute(
                select(ProjectConfigVersion).where(
                    ProjectConfigVersion.project_id == project.id,
                    ProjectConfigVersion.version == version,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("配置版本不存在", details={"version": version})
        if row.review_decision != DECISION_PENDING:
            raise StateConflictError(
                "该配置版本已审核",
                details={"version": version, "decision": row.review_decision},
            )

        now = datetime.now(UTC)
        row.reviewed_by = reviewer
        row.review_comment = comment
        row.reviewed_at = now

        if decision == "reject":
            # projects 行只保存审核通过的配置，驳回无需回滚
            row.review_decision = DECISION_REJECTED
            await self._session.flush()
            return _to_info(project)

        # 审核时二次校验，避免历史脏数据绕过命令白名单与路径规则
        config = self._revalidate(row.config)
        for field, value in config.to_project_fields().items():
            setattr(project, field, value)
        project.config_version = row.version
        project.config_status = CONFIG_STATUS_ACTIVE
        project.status = PROJECT_STATUS_ACTIVE
        project.reviewed_by = reviewer
        project.reviewed_at = now
        row.review_decision = DECISION_APPROVED

        await self._sync_owners(project.id, config)
        await self._session.flush()
        return _to_info(project)

    # ------------------------------------------------------------------ 成员
    async def list_members(self, project_key: str) -> list[MemberInfo]:
        project = await self._require_project(project_key)
        rows = (
            await self._session.execute(
                select(ProjectMember, User)
                .join(User, User.id == ProjectMember.user_id)
                .where(ProjectMember.project_id == project.id)
                .order_by(User.external_id, ProjectMember.role)
            )
        ).all()
        return [_to_member(member, user) for member, user in rows]

    async def add_member(
        self,
        *,
        project_key: str,
        external_id: str,
        role: ProjectRole,
        scopes: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> MemberInfo:
        """添加成员与角色；外部身份尚未落库时创建占位用户。"""
        project = await self._require_project(project_key)
        if not external_id.strip():
            raise InvalidArgumentError("成员标识不能为空")
        user = await self._ensure_user(external_id.strip(), name=name)

        existing = (
            await self._session.execute(
                select(ProjectMember.id).where(
                    ProjectMember.project_id == project.id,
                    ProjectMember.user_id == user.id,
                    ProjectMember.role == str(role),
                )
            )
        ).first()
        if existing is not None:
            raise StateConflictError(
                "成员已持有该角色",
                details={"external_id": user.external_id, "role": str(role)},
            )

        member = ProjectMember(
            project_id=project.id,
            user_id=user.id,
            role=str(role),
            scopes=dict(scopes or {}),
        )
        self._session.add(member)
        await self._session.flush()
        await self._session.refresh(member)
        return _to_member(member, user)

    # ------------------------------------------------------------------ 内部
    async def _require_project(self, project_key: str) -> Project:
        row = (
            await self._session.execute(select(Project).where(Project.project_key == project_key))
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("项目不存在", details={"project_key": project_key})
        return row

    async def _pending_version(self, project_id: uuid.UUID) -> ProjectConfigVersion | None:
        return (
            await self._session.execute(
                select(ProjectConfigVersion).where(
                    ProjectConfigVersion.project_id == project_id,
                    ProjectConfigVersion.review_decision == DECISION_PENDING,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    def _revalidate(config: dict[str, Any]) -> ProjectConfig:
        try:
            return ProjectConfig.model_validate(config)
        except Exception as exc:  # pydantic 校验失败
            raise InvalidArgumentError(
                "配置版本内容无法通过校验", details={"reason": type(exc).__name__}
            ) from exc

    async def _ensure_user(self, external_id: str, *, name: str | None = None) -> User:
        user = (
            await self._session.execute(select(User).where(User.external_id == external_id))
        ).scalar_one_or_none()
        if user is not None:
            return user
        user = User(
            external_id=external_id,
            name=name or external_id,
            platform_role="developer",
            status="active",
        )
        self._session.add(user)
        await self._session.flush()
        return user

    async def _sync_owners(self, project_id: uuid.UUID, config: ProjectConfig) -> None:
        """把 owners 落到 project_members；已有角色不重复添加。"""
        for role, external_ids in config.owner_ids().items():
            for external_id in external_ids:
                user = await self._ensure_user(external_id)
                existing = (
                    await self._session.execute(
                        select(ProjectMember.id).where(
                            ProjectMember.project_id == project_id,
                            ProjectMember.user_id == user.id,
                            ProjectMember.role == role,
                        )
                    )
                ).first()
                if existing is None:
                    self._session.add(
                        ProjectMember(
                            project_id=project_id,
                            user_id=user.id,
                            role=role,
                            scopes={},
                        )
                    )
