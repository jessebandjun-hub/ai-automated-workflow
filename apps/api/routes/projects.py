"""项目管理接口（docs/03 第 3.2 节）。

配置生效规则：注册与更新只产生待审核版本，审核通过后才写入 projects 行并生效；
未生效的项目不能同步与索引，工具网关同样拒绝读取。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import CurrentUserDep, SettingsDep, get_current_user
from packages.common.errors import PermissionDeniedError, StateConflictError
from packages.db.models.context import ProjectIndex
from packages.db.session import get_session
from packages.permissions import (
    PlatformRole,
    ProjectRole,
    ensure_platform_role,
    ensure_project_role,
)
from packages.schemas import (
    ConfigVersionResponse,
    ContextStatusResponse,
    CurrentUser,
    IndexStatusResponse,
    MemberCreateRequest,
    MemberResponse,
    Page,
    PageParams,
    ProjectRegisterRequest,
    ProjectResponse,
    ProjectReviewRequest,
    ProjectUpdateRequest,
    SyncResponse,
)
from services.context.factory import build_git
from services.context.locking import claim_project
from services.context.store import INDEX_TYPES, IndexRecord, SqlContextStore
from services.project.service import (
    CONFIG_STATUS_ACTIVE,
    PROJECT_STATUS_ACTIVE,
    ConfigVersionInfo,
    MemberInfo,
    ProjectInfo,
    ProjectService,
)

router = APIRouter(dependencies=[Depends(get_current_user)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _is_platform_admin(user: CurrentUser) -> bool:
    return user.platform_role == str(PlatformRole.PLATFORM_ADMIN)


def _to_response(
    project: ProjectInfo,
    *,
    pending_version: int | None = None,
    roles: Iterable[str] = (),
) -> ProjectResponse:
    return ProjectResponse(
        project_id=project.project_key,
        name=project.name,
        description=project.description,
        repo_provider=project.repo_provider,
        repository_url=project.repository_url,
        default_branch=project.default_branch,
        protected_branches=list(project.protected_branches),
        tech_stack=dict(project.tech_stack),
        commands=dict(project.commands),
        context=dict(project.context_config),
        permissions=dict(project.permissions),
        limits=dict(project.limits),
        privacy_level=project.privacy_level,
        config_version=project.config_version,
        config_status=project.config_status,
        status=project.status,
        pending_version=pending_version,
        roles=sorted(roles),
    )


async def _roles_for(service: ProjectService, user: CurrentUser, project_key: str) -> list[str]:
    if _is_platform_admin(user):
        return []
    roles = await service.roles_for(project_key=project_key, external_id=user.external_id)
    return sorted(str(role) for role in roles)


def _to_version_response(version: ConfigVersionInfo) -> ConfigVersionResponse:
    return ConfigVersionResponse(
        version=version.version,
        review_decision=version.review_decision,
        submitted_by=version.submitted_by,
        reviewed_by=version.reviewed_by,
        review_comment=version.review_comment,
        created_at=version.created_at,
        reviewed_at=version.reviewed_at,
        project_yaml=version.raw_yaml,
        config=dict(version.config),
    )


def _to_member_response(member: MemberInfo) -> MemberResponse:
    return MemberResponse(
        user_id=str(member.user_id),
        external_id=member.external_id,
        name=member.name,
        email=member.email,
        role=member.role,
        scopes=dict(member.scopes),
        created_at=member.created_at,
    )


def _to_index_response(record: IndexRecord) -> IndexStatusResponse:
    return IndexStatusResponse(
        index_type=record.index_type,
        version=record.version,
        branch=record.branch,
        commit=record.commit_sha,
        status=record.status,
        attempt=record.attempt,
        stats=dict(record.stats),
        error_message=record.error_message,
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


async def _ensure_project_access(
    service: ProjectService,
    user: CurrentUser,
    project_key: str,
    *allowed: ProjectRole,
) -> None:
    """平台管理员放行；其余用户必须是项目成员，且持有允许的角色之一。

    提交注册者在项目配置尚未生效前视为维护者：可以查看、修订并重新提交待审核配置，
    避免首版配置被驳回后无法再提交。
    """
    if _is_platform_admin(user):
        return
    roles = await service.roles_for(project_key=project_key, external_id=user.external_id)
    if roles:
        if allowed:
            ensure_project_role(roles, *allowed)
        return
    project = await service.get_project(project_key)
    if project.created_by == user.external_id and (
        not allowed or project.config_status != CONFIG_STATUS_ACTIVE
    ):
        return
    if allowed:
        ensure_project_role(roles, *allowed)
    raise PermissionDeniedError(
        "不是该项目成员", details={"project_id": project_key, "layer": "project_member"}
    )


async def _ensure_effective(project: ProjectInfo) -> None:
    """同步与索引只允许作用于已审核生效的项目。"""
    if project.status != PROJECT_STATUS_ACTIVE or project.config_status != CONFIG_STATUS_ACTIVE:
        raise StateConflictError(
            "项目配置尚未审核生效，不能同步或索引",
            details={
                "project_id": project.project_key,
                "status": project.status,
                "config_status": project.config_status,
            },
        )


async def _latest_indexes(session: AsyncSession, project_id: uuid.UUID) -> dict[str, IndexRecord]:
    store = SqlContextStore(session)
    latest: dict[str, IndexRecord] = {}
    for index_type in INDEX_TYPES:
        record = await store.latest_index(project_id=project_id, index_type=index_type)
        if record is not None:
            latest[index_type] = record
    return latest


async def _queue_index(
    session: AsyncSession, project: ProjectInfo, commit: str, *, full: bool
) -> str:
    """使用独立的 sync 类型保存任务，不覆盖四类索引的成功版本。"""
    store = SqlContextStore(session)
    if not await claim_project(session, project.id):
        raise StateConflictError("项目正被处理，请稍后重试")
    previous = await store.latest_index(project_id=project.id, index_type="sync")
    if previous and previous.status == "running":
        raise StateConflictError("项目索引正在运行，请稍后重试")
    job = await store.begin_index(
        project_id=project.id,
        index_type="sync",
        version=f"sync_{uuid.uuid4().hex}",
        branch=project.default_branch,
        commit_sha=commit,
        attempt=1,
    )
    row = await session.get(ProjectIndex, job.id)
    assert row is not None
    row.stats = {"full": full, "config_version": project.config_version}
    await session.commit()
    return job.version


@router.post("", response_model=ProjectResponse, summary="注册项目")
async def create_project(
    payload: ProjectRegisterRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> ProjectResponse:
    """提交 project.yaml 进入待审核；platform_admin 与 developer 可提交。"""
    ensure_platform_role(
        PlatformRole(user.platform_role), PlatformRole.PLATFORM_ADMIN, PlatformRole.DEVELOPER
    )
    service = ProjectService(session)
    project = await service.register(raw_yaml=payload.project_yaml, submitted_by=user.external_id)
    await session.commit()
    return _to_response(
        project,
        pending_version=project.config_version,
        roles=await _roles_for(service, user, project.project_key),
    )


@router.get("", response_model=Page[ProjectResponse], summary="项目列表")
async def list_projects(
    user: CurrentUserDep,
    session: SessionDep,
    page: Annotated[PageParams, Depends()],
    status: Annotated[str | None, Query(description="按 status 或 config_status 过滤")] = None,
    keyword: Annotated[str | None, Query(max_length=128)] = None,
) -> Page[ProjectResponse]:
    """按可见性返回项目：平台管理员看全部，其余用户只看自己参与的项目。"""
    service = ProjectService(session)
    projects = await service.list_projects(
        external_id=user.external_id,
        is_platform_admin=_is_platform_admin(user),
        status=status,
        keyword=keyword,
    )
    roles_by_key: dict[str, set[ProjectRole]] = (
        {}
        if _is_platform_admin(user)
        else await service.roles_by_project_key(external_id=user.external_id)
    )
    items = [
        _to_response(
            project,
            roles=sorted(str(role) for role in roles_by_key.get(project.project_key, set())),
        )
        for project in projects
    ]
    return Page[ProjectResponse](
        total=len(items),
        page=page.page,
        page_size=page.page_size,
        items=items[page.offset : page.offset + page.page_size],
    )


@router.get("/{project_id}", response_model=ProjectResponse, summary="项目详情")
async def get_project(
    project_id: str, user: CurrentUserDep, session: SessionDep
) -> ProjectResponse:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id)
    project = await service.get_project(project_id)
    pending = await service.pending_version(project_id)
    return _to_response(
        project,
        pending_version=pending.version if pending else None,
        roles=await _roles_for(service, user, project_id),
    )


@router.put("/{project_id}", response_model=ConfigVersionResponse, summary="更新项目配置")
async def update_project(
    project_id: str,
    payload: ProjectUpdateRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> ConfigVersionResponse:
    """生成新配置版本待审核；审核通过前已生效配置不变。"""
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id, ProjectRole.MAINTAINER)
    version = await service.submit_update(
        project_key=project_id, raw_yaml=payload.project_yaml, submitted_by=user.external_id
    )
    await session.commit()
    return _to_version_response(version)


@router.post("/{project_id}/review", response_model=ProjectResponse, summary="审核项目配置")
async def review_project(
    project_id: str,
    payload: ProjectReviewRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> ProjectResponse:
    """仅平台管理员可审核；通过即生效，驳回不影响已生效配置。"""
    ensure_platform_role(PlatformRole(user.platform_role), PlatformRole.PLATFORM_ADMIN)
    service = ProjectService(session)
    project = await service.review(
        project_key=project_id,
        version=payload.version,
        decision=payload.decision,
        reviewer=user.external_id,
        comment=payload.comment,
    )
    await session.commit()
    return _to_response(project, roles=await _roles_for(service, user, project_id))


@router.post("/{project_id}/sync", response_model=SyncResponse, summary="触发 Git 同步与索引更新")
async def sync_project(
    project_id: str,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
) -> SyncResponse:
    """同步远端并按变更文件增量更新索引；索引在后台执行，状态见 /context。"""
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id, ProjectRole.MAINTAINER)
    project = await service.get_project(project_id)
    await _ensure_effective(project)

    latest = await _latest_indexes(session, project.id)
    for record in latest.values():
        if record.status == "running":
            raise StateConflictError(
                "项目索引正在运行，请稍后重试",
                details={"index_type": record.index_type, "version": record.version},
            )

    branch = project.default_branch
    git = build_git(project, settings)
    try:
        await git.sync()
        commit = await git.resolve_commit(branch)
        base = latest["code"].commit_sha if "code" in latest else None
        changed_files = 0 if base == commit else len(await git.changed_files(base or "", commit))
    finally:
        await git.aclose()

    sync_id = await _queue_index(session, project, commit, full=False)
    return SyncResponse(
        project_id=project.project_key,
        sync_id=sync_id,
        branch=branch,
        commit=commit,
        full=base is None,
        changed_files=changed_files,
    )


@router.get(
    "/{project_id}/context", response_model=ContextStatusResponse, summary="查看上下文与索引状态"
)
async def get_project_context(
    project_id: str, user: CurrentUserDep, session: SessionDep
) -> ContextStatusResponse:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id)
    project = await service.get_project(project_id)

    store = SqlContextStore(session)
    latest = await _latest_indexes(session, project.id)
    documents = await store.list_documents(project_id=project.id)
    finished = [record.finished_at for record in latest.values() if record.finished_at]
    sync = await store.latest_index(project_id=project.id, index_type="sync")
    return ContextStatusResponse(
        sync={"id": sync.version, "status": sync.status} if sync else None,
        project_id=project.project_key,
        branch=project.default_branch,
        indexes=[
            _to_index_response(latest[index_type])
            for index_type in INDEX_TYPES
            if index_type in latest
        ],
        document_count=len(documents),
        last_synced_at=max(finished) if finished else None,
    )


@router.post(
    "/{project_id}/context/reindex", response_model=SyncResponse, summary="触发全量重建索引"
)
async def reindex_project(
    project_id: str,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
) -> SyncResponse:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id, ProjectRole.MAINTAINER)
    project = await service.get_project(project_id)
    await _ensure_effective(project)

    latest = await _latest_indexes(session, project.id)
    for record in latest.values():
        if record.status == "running":
            raise StateConflictError(
                "项目索引正在运行，请稍后重试",
                details={"index_type": record.index_type, "version": record.version},
            )

    branch = project.default_branch
    git = build_git(project, settings)
    try:
        await git.sync()
        commit = await git.resolve_commit(branch)
        changed_files = len(await git.list_files(commit))
    finally:
        await git.aclose()

    sync_id = await _queue_index(session, project, commit, full=True)
    return SyncResponse(
        project_id=project.project_key,
        sync_id=sync_id,
        branch=branch,
        commit=commit,
        full=True,
        changed_files=changed_files,
    )


@router.get("/{project_id}/members", response_model=list[MemberResponse], summary="项目成员列表")
async def list_members(
    project_id: str, user: CurrentUserDep, session: SessionDep
) -> list[MemberResponse]:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id)
    members = await service.list_members(project_id)
    return [_to_member_response(member) for member in members]


@router.post("/{project_id}/members", response_model=MemberResponse, summary="添加项目成员")
async def add_member(
    project_id: str,
    payload: MemberCreateRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> MemberResponse:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id, ProjectRole.MAINTAINER)
    member = await service.add_member(
        project_key=project_id,
        external_id=payload.external_id,
        role=ProjectRole(payload.role),
        scopes=payload.scopes,
        name=payload.name,
    )
    await session.commit()
    return _to_member_response(member)


@router.get(
    "/{project_id}/config-versions",
    response_model=list[ConfigVersionResponse],
    summary="配置版本与审核记录",
)
async def list_config_versions(
    project_id: str, user: CurrentUserDep, session: SessionDep
) -> list[ConfigVersionResponse]:
    service = ProjectService(session)
    await _ensure_project_access(service, user, project_id)
    versions = await service.list_config_versions(project_id)
    return [_to_version_response(version) for version in versions]
