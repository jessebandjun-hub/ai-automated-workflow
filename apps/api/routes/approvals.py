"""方案审批：项目审批人可查询待办、查看方案、通过或驳回。"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import CurrentUserDep, get_current_user
from packages.common.errors import InvalidArgumentError, NotFoundError, NotImplementedYetError
from packages.db.models.approval import Approval
from packages.db.models.project import ProjectMember
from packages.db.models.task import Task
from packages.db.models.user import User
from packages.db.session import get_session
from packages.permissions import PlatformRole, ProjectRole
from packages.schemas import CurrentUser
from services.approval import (
    ApprovalAction,
    ApprovalInfo,
    ApproverIdentity,
    SqlApprovalRepository,
    SqlSolutionRepository,
    ensure_can_approve,
)
from services.orchestrator.dependencies import build_sql_dependencies
from services.project.service import ProjectService
from services.task.service import TaskService
from services.task.state_machine import TaskStatus

router = APIRouter(dependencies=[Depends(get_current_user)])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    comment: str | None = Field(default=None, max_length=4000)


async def _resolve(
    ref: str, user: CurrentUser, session: AsyncSession
) -> tuple[ApprovalInfo, ApproverIdentity]:
    approval = await SqlApprovalRepository(session).get(ref)
    task = await TaskService(session).get(str(approval.task_id))
    if not task.project_key or approval.approval_type != "solution":
        raise NotFoundError("方案审批单不存在")
    roles = await ProjectService(session).roles_for(
        project_key=task.project_key, external_id=user.external_id
    )
    identity = ApproverIdentity(
        user.external_id, user.name, PlatformRole(user.platform_role), frozenset(roles)
    )
    ensure_can_approve(identity)
    return approval, identity


@router.get("", summary="我的审批记录")
@router.get("/pending", summary="我的待审批", name="pending_approvals")
async def list_approvals(
    request: Request,
    user: CurrentUserDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[dict[str, Any]]:
    statement = (
        select(Approval.id, Approval.decision, Approval.created_at, Task.task_no, Task.title)
        .join(Task, Task.id == Approval.task_id)
        .where(Approval.approval_type == "solution")
    )
    if request.url.path.endswith("/pending"):
        statement = statement.where(
            Approval.decision == "pending", Task.status == TaskStatus.PENDING_SOLUTION_APPROVAL
        )
    if user.platform_role != PlatformRole.PLATFORM_ADMIN:
        allowed = (
            select(ProjectMember.project_id)
            .join(User, User.id == ProjectMember.user_id)
            .where(User.external_id == user.external_id, ProjectMember.role == ProjectRole.APPROVER)
        )
        statement = statement.where(Task.project_id.in_(allowed))
    rows = await session.execute(
        statement.order_by(Approval.created_at.desc(), Approval.id).offset(offset).limit(limit)
    )
    return [dict(row) for row in rows.mappings()]


@router.get("/{approval_id}", summary="审批详情")
async def get_approval(
    approval_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> dict[str, Any]:
    approval, _ = await _resolve(str(approval_id), user, session)
    solution = await SqlSolutionRepository(session).get(
        approval.task_id, approval.solution_version or 0
    )
    if solution.id != approval.solution_id:
        raise NotFoundError("方案版本不存在")
    return {
        "approval": approval,
        "solution": solution.content,
        "git": solution.context_snapshot.get("git"),
    }


async def _decide(
    approval_id: uuid.UUID,
    action: ApprovalAction,
    payload: DecisionRequest,
    user: CurrentUser,
    session: AsyncSession,
) -> ApprovalInfo:
    ref = str(approval_id)
    _, identity = await _resolve(ref, user, session)
    result = await build_sql_dependencies(session).approvals.decide(
        ref, action=action, approver=identity, comment=payload.comment
    )
    await session.commit()
    return result


@router.post("/{approval_id}/approve", summary="通过方案")
async def approve(
    approval_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, payload: DecisionRequest
) -> ApprovalInfo:
    return await _decide(approval_id, ApprovalAction.APPROVE, payload, user, session)


@router.post("/{approval_id}/reject", summary="驳回并返工")
async def reject(
    approval_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, payload: DecisionRequest
) -> ApprovalInfo:
    if not payload.comment:
        raise InvalidArgumentError("请写明需要修改的地方")
    return await _decide(approval_id, ApprovalAction.REJECT, payload, user, session)


@router.post("", summary="手动创建审批单")
async def create_approval() -> None:
    raise NotImplementedYetError("方案审批单由编排器自动创建")


@router.post("/{approval_id}/feedback", summary="补充意见")
async def feedback(approval_id: str) -> None:
    raise NotImplementedYetError("审批意见（P3-3）")
