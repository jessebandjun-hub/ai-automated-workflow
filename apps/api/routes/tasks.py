"""任务管理接口（docs/03 第 3.3 节）。

状态转移统一由 services/task 执行；权限按 docs/03 表格判定：
创建需 developer，详情/事件/Run 需项目成员，启动/取消/恢复需创建者或 maintainer。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import CurrentUserDep, get_current_user
from packages.common.errors import NotFoundError, PermissionDeniedError, StateConflictError
from packages.db.session import get_session, get_session_factory
from packages.permissions import (
    PlatformRole,
    ProjectRole,
    ensure_platform_role,
    ensure_project_role,
)
from packages.schemas import (
    AgentRunResponse,
    CurrentUser,
    Page,
    PageParams,
    TaskCancelRequest,
    TaskCreateRequest,
    TaskEventResponse,
    TaskResponse,
    TaskResumeRequest,
)
from services.context.snapshot import SqlSnapshotStore, snapshot_from_row
from services.project.service import ProjectService
from services.task.events import SSE_MEDIA_TYPE, SqlTaskEventSource, stream_task_events
from services.task.service import AgentRunInfo, TaskEventInfo, TaskInfo, TaskService

router = APIRouter(dependencies=[Depends(get_current_user)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _is_platform_admin(user: CurrentUser) -> bool:
    return user.platform_role == str(PlatformRole.PLATFORM_ADMIN)


def _to_response(task: TaskInfo, *, can_operate: bool = False) -> TaskResponse:
    return TaskResponse(
        task_id=task.id,
        task_no=task.task_no,
        project_key=task.project_key,
        project_name=task.project_name,
        title=task.title,
        description=task.description,
        task_type=task.task_type,
        priority=task.priority,
        status=task.status,
        creator_external_id=task.creator_external_id,
        source_channel=task.source_channel,
        source_event_id=task.source_event_id,
        current_version=task.current_version,
        solution_version=task.solution_version,
        snapshot_id=task.snapshot_id,
        token_budget=task.token_budget,
        token_used=task.token_used,
        cost_amount=task.cost_amount,
        error_message=task.error_message,
        version=task.version,
        created_at=task.created_at,
        updated_at=task.updated_at,
        completed_at=task.completed_at,
        can_operate=can_operate,
    )


def _to_event_response(event: TaskEventInfo) -> TaskEventResponse:
    return TaskEventResponse(
        id=event.id,
        event_type=event.event_type,
        from_status=event.from_status,
        to_status=event.to_status,
        actor_type=event.actor_type,
        actor_id=event.actor_id,
        agent_run_id=event.agent_run_id,
        payload=event.payload,
        trace_id=event.trace_id,
        created_at=event.created_at,
    )


def _to_run_response(run: AgentRunInfo) -> AgentRunResponse:
    return AgentRunResponse(
        run_id=run.id,
        task_id=run.task_id,
        task_version=run.task_version,
        agent_type=run.agent_type,
        stage=run.stage,
        model_name=run.model_name,
        model_provider=run.model_provider,
        prompt_version=run.prompt_version,
        snapshot_id=run.snapshot_id,
        status=run.status,
        attempt=run.attempt,
        input=run.input,
        output=run.output,
        token_usage=run.token_usage,
        tool_calls=run.tool_calls,
        error_code=run.error_code,
        error_message=run.error_message,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


async def _ensure_readable(task: TaskInfo, user: CurrentUser, projects: ProjectService) -> None:
    """项目成员或任务创建者可读；平台管理员放行。"""
    if _is_platform_admin(user) or task.creator_external_id == user.external_id:
        return
    if task.project_key is not None:
        roles = await projects.roles_for(project_key=task.project_key, external_id=user.external_id)
        if roles:
            return
    raise PermissionDeniedError(
        "不是该项目成员", details={"task_no": task.task_no, "layer": "project_member"}
    )


async def _ensure_actor(task: TaskInfo, user: CurrentUser, projects: ProjectService) -> None:
    """创建者或项目 maintainer 可执行启动/取消/恢复；平台管理员放行。"""
    if _is_platform_admin(user) or task.creator_external_id == user.external_id:
        return
    if task.project_key is not None:
        roles = await projects.roles_for(project_key=task.project_key, external_id=user.external_id)
        ensure_project_role(roles, ProjectRole.MAINTAINER)
        return
    raise PermissionDeniedError(
        "只有任务创建者或项目维护者可执行该操作",
        details={"task_no": task.task_no, "layer": "task_actor"},
    )


def _can_operate(task: TaskInfo, user: CurrentUser, roles: set[ProjectRole]) -> bool:
    return (
        _is_platform_admin(user)
        or task.creator_external_id == user.external_id
        or ProjectRole.MAINTAINER in roles
    )


@router.post("", response_model=TaskResponse, summary="创建任务")
async def create_task(
    payload: TaskCreateRequest, user: CurrentUserDep, session: SessionDep
) -> TaskResponse:
    ensure_platform_role(
        PlatformRole(user.platform_role), PlatformRole.PLATFORM_ADMIN, PlatformRole.DEVELOPER
    )
    if payload.project_key and not _is_platform_admin(user):
        roles = await ProjectService(session).roles_for(
            project_key=payload.project_key, external_id=user.external_id
        )
        ensure_project_role(roles, ProjectRole.MAINTAINER, ProjectRole.DEVELOPER)
    task = await TaskService(session).create(
        project_key=payload.project_key,
        title=payload.title,
        description=payload.description,
        raw_input=payload.raw_input,
        task_type=payload.task_type,
        priority=payload.priority,
        source_channel=payload.source_channel,
        source_event_id=payload.source_event_id,
        constraints=payload.constraints,
        creator_external_id=user.external_id,
        creator_name=user.name,
        creator_role=user.platform_role,
    )
    await session.commit()
    return _to_response(task, can_operate=True)


@router.get("", response_model=Page[TaskResponse], summary="任务列表")
async def list_tasks(
    user: CurrentUserDep,
    session: SessionDep,
    page: Annotated[PageParams, Depends()],
    project_key: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
    creator: Annotated[str | None, Query(max_length=128, description="创建人 external_id")] = None,
) -> Page[TaskResponse]:
    items, total = await TaskService(session).list_tasks(
        external_id=user.external_id,
        is_platform_admin=_is_platform_admin(user),
        project_key=project_key,
        status=status,
        creator_external_id=creator,
        limit=page.page_size,
        offset=page.offset,
    )
    roles_by_key: dict[str, set[ProjectRole]] = (
        {}
        if _is_platform_admin(user)
        else await ProjectService(session).roles_by_project_key(external_id=user.external_id)
    )
    return Page[TaskResponse](
        total=total,
        page=page.page,
        page_size=page.page_size,
        items=[
            _to_response(
                task,
                can_operate=_can_operate(
                    task, user, roles_by_key.get(task.project_key or "", set())
                ),
            )
            for task in items
        ],
    )


@router.get("/{task_id}", response_model=TaskResponse, summary="任务详情")
async def get_task(task_id: str, user: CurrentUserDep, session: SessionDep) -> TaskResponse:
    service = TaskService(session)
    projects = ProjectService(session)
    task = await service.get(task_id)
    await _ensure_readable(task, user, projects)
    roles: set[ProjectRole] = (
        await projects.roles_for(project_key=task.project_key, external_id=user.external_id)
        if task.project_key is not None
        else set()
    )
    return _to_response(task, can_operate=_can_operate(task, user, roles))


@router.post("/{task_id}/start", response_model=TaskResponse, summary="启动任务")
async def start_task(task_id: str, user: CurrentUserDep, session: SessionDep) -> TaskResponse:
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_actor(task, user, ProjectService(session))
    if not task.project_key:
        raise StateConflictError("请创建关联到已生效项目的任务后再启动")
    started = await service.start(task_id, actor_type="user", actor_id=user.external_id)
    await session.commit()
    return _to_response(started, can_operate=True)


@router.post("/{task_id}/cancel", response_model=TaskResponse, summary="取消任务")
async def cancel_task(
    task_id: str,
    payload: TaskCancelRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> TaskResponse:
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_actor(task, user, ProjectService(session))
    cancelled = await service.cancel(
        task_id, actor_type="user", actor_id=user.external_id, reason=payload.reason
    )
    # 无论取消前读到的是什么状态，都关闭该任务残留的待审批单与待审批方案，
    # 避免与 Worker 提交方案的并发窗口留下待审批记录。
    from services.approval import (
        DECISION_PENDING,
        SOLUTION_STATUS_PENDING,
        SqlApprovalRepository,
        SqlSolutionRepository,
    )

    approvals = SqlApprovalRepository(session)
    solutions = SqlSolutionRepository(session)
    for approval in await approvals.list_for_task(cancelled.id):
        if approval.decision != DECISION_PENDING:
            continue
        try:
            await approvals.decide(
                str(approval.id),
                decision="cancelled",
                approver_id=user.external_id,
                comment=payload.reason,
            )
        except StateConflictError:
            continue  # 审批人并发处理了该审批单，任务取消不受影响
        if approval.solution_version is None:
            continue
        try:
            solution = await solutions.get(cancelled.id, approval.solution_version)
        except NotFoundError:
            continue
        if solution.status == SOLUTION_STATUS_PENDING:
            try:
                await solutions.set_status(solution, "cancelled")
            except StateConflictError:
                continue
    await session.commit()
    return _to_response(cancelled, can_operate=True)


@router.post("/{task_id}/resume", response_model=TaskResponse, summary="补充信息后恢复任务")
async def resume_task(
    task_id: str,
    payload: TaskResumeRequest,
    user: CurrentUserDep,
    session: SessionDep,
) -> TaskResponse:
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_actor(task, user, ProjectService(session))
    resumed = await service.resume(
        task_id, actor_type="user", actor_id=user.external_id, supplement=payload.supplement
    )
    await session.commit()
    return _to_response(resumed, can_operate=True)


@router.get("/{task_id}/events", response_model=None, summary="任务事件（SSE 或分页）")
async def list_task_events(
    task_id: str,
    user: CurrentUserDep,
    session: SessionDep,
    accept: Annotated[str | None, Header()] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    after_id: Annotated[int | None, Query(ge=0, description="只返回该事件 ID 之后的事件")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> Response | list[TaskEventResponse]:
    """Accept: text/event-stream 时推送 SSE（支持 Last-Event-ID 续订），否则分页返回。"""
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_readable(task, user, ProjectService(session))

    if accept is not None and SSE_MEDIA_TYPE in accept:
        start = after_id
        if start is None and last_event_id is not None and last_event_id.isdigit():
            start = int(last_event_id)
        # 流式响应可能持续 15 分钟，不长期占用鉴权查询的连接。
        await session.close()
        return StreamingResponse(
            stream_task_events(
                SqlTaskEventSource(get_session_factory()), task_ref=task.task_no, after_id=start
            ),
            media_type=SSE_MEDIA_TYPE,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    events = await service.list_events(task_id, after_id=after_id, limit=limit)
    return [_to_event_response(event) for event in events]


@router.get("/{task_id}/runs", response_model=list[AgentRunResponse], summary="Agent 执行记录列表")
async def list_task_runs(
    task_id: str, user: CurrentUserDep, session: SessionDep
) -> list[AgentRunResponse]:
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_readable(task, user, ProjectService(session))
    runs = await service.list_runs(task_id)
    return [_to_run_response(run) for run in runs]


@router.get(
    "/{task_id}/runs/{run_id}", response_model=AgentRunResponse, summary="Agent 执行记录详情"
)
async def get_task_run(
    task_id: str, run_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> AgentRunResponse:
    service = TaskService(session)
    task = await service.get(task_id)
    await _ensure_readable(task, user, ProjectService(session))
    return _to_run_response(await service.get_run(task_id, run_id))


@router.get("/{task_id}/context", summary="任务上下文快照")
async def get_task_context(
    task_id: str, user: CurrentUserDep, session: SessionDep
) -> dict[str, object]:
    task = await TaskService(session).get(task_id)
    await _ensure_readable(task, user, ProjectService(session))
    row = await SqlSnapshotStore(session).current(task.id, task.current_version, task.snapshot_id)
    snapshot = snapshot_from_row(row) if row else None
    if snapshot is None:
        raise NotFoundError("尚无当前任务快照")
    return snapshot.to_payload()


@router.get("/{task_id}/report", summary="研发分析报告")
async def get_task_report(
    task_id: str, user: CurrentUserDep, session: SessionDep
) -> dict[str, str]:
    task = await TaskService(session).get(task_id)
    await _ensure_readable(task, user, ProjectService(session))
    row = await SqlSnapshotStore(session).current(task.id, task.current_version, task.snapshot_id)
    report = row.payload.get("report") if row else None
    if not isinstance(report, str):
        raise NotFoundError("尚未生成分析报告")
    return {"markdown": report}
