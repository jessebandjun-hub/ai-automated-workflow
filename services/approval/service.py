"""审批服务（最小版，docs/05 P3-4）：方案审批单的创建、审批动作与状态转移。

- 创建审批单按「任务 + 方案版本」幂等，重复创建返回既有审批单；
- 审批动作校验审批人权限与方案版本一致性，再驱动任务离开闸门：
  通过 → approved，驳回 → designing；转移必须携带 approval_id；
- 权限沿用 packages/permissions 的既有角色：平台管理员或项目 approver 才可审批
  （docs/01 第 8 节、docs/05 Q-06：审批人来源为项目 approvers 列表 + 平台管理员）。

代码审批与部署审批、钉钉卡片与回调、授权范围模型不在本阶段范围内。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from packages.common.errors import StateConflictError
from packages.permissions import PlatformRole, ProjectRole, ensure_project_role
from services.approval.repository import (
    APPROVAL_TYPE_SOLUTION,
    DECISION_APPROVED,
    DECISION_PENDING,
    DECISION_REJECTED,
    ApprovalInfo,
    ApprovalRepository,
    SolutionRepository,
)
from services.task.repository import TaskRepository
from services.task.service import TaskInfo
from services.task.state_machine import TaskStatus

STAGE_SOLUTION_APPROVAL = "solution_approval"


class ApprovalAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True)
class ApproverIdentity:
    """审批人身份与角色；由调用方从平台身份与项目成员解析后传入。"""

    external_id: str
    name: str
    platform_role: PlatformRole
    project_roles: frozenset[ProjectRole] = frozenset()


def ensure_can_approve(approver: ApproverIdentity) -> None:
    """审批人必须是平台管理员或项目 approver；maintainer 不等于审批人。"""
    if approver.platform_role is PlatformRole.PLATFORM_ADMIN:
        return
    ensure_project_role(set(approver.project_roles), ProjectRole.APPROVER)


def solution_approval_key(*, task_id: uuid.UUID, solution_version: int) -> str:
    """方案审批幂等键：同一任务同一方案版本只对应一张审批单。"""
    return f"{APPROVAL_TYPE_SOLUTION}:{task_id}:v{solution_version}"


class ApprovalService:
    """方案审批闸门：创建审批单与审批动作；状态转移统一走 TaskRepository。"""

    def __init__(
        self,
        *,
        approvals: ApprovalRepository,
        tasks: TaskRepository,
        solutions: SolutionRepository,
        validate_snapshot: Callable[[TaskInfo], Awaitable[bool]] | None = None,
    ) -> None:
        self._approvals = approvals
        self._tasks = tasks
        self._solutions = solutions
        self._validate_snapshot = validate_snapshot

    async def create_solution_approval(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        solution_id: uuid.UUID,
        solution_version: int,
        snapshot_id: uuid.UUID,
        requester_id: str,
    ) -> ApprovalInfo:
        """创建方案审批单；同一任务同一方案版本重复创建时返回既有审批单。"""
        return await self._approvals.create(
            task_id=task_id,
            task_version=task_version,
            approval_type=APPROVAL_TYPE_SOLUTION,
            solution_id=solution_id,
            solution_version=solution_version,
            snapshot_id=snapshot_id,
            requester_id=requester_id,
            idempotency_key=solution_approval_key(
                task_id=task_id, solution_version=solution_version
            ),
        )

    async def decide(
        self,
        approval_id: str,
        *,
        action: ApprovalAction,
        approver: ApproverIdentity,
        comment: str | None = None,
    ) -> ApprovalInfo:
        """审批动作：权限、方案版本一致性与状态机校验通过后记录决策并转移任务状态。

        同一审批单的重复动作只生效一次：决策相同时返回首次结果，不产生状态变更。
        """
        ensure_can_approve(approver)
        approval = await self._approvals.get(approval_id)
        if approval.approval_type != APPROVAL_TYPE_SOLUTION:
            raise StateConflictError(
                "当前只支持方案审批",
                details={"approval_id": approval_id, "approval_type": approval.approval_type},
            )

        decision = DECISION_APPROVED if action is ApprovalAction.APPROVE else DECISION_REJECTED
        if approval.decision != DECISION_PENDING:
            if approval.decision == decision:
                return approval
            raise StateConflictError(
                "审批单已处理",
                details={"approval_id": approval_id, "decision": approval.decision},
            )

        task = await self._tasks.get(str(approval.task_id))
        if (
            task.status != TaskStatus.PENDING_SOLUTION_APPROVAL
            or approval.solution_version != task.solution_version
        ):
            # 迟到的旧单不得阻塞另一张新单。
            raise StateConflictError("当前任务已不再等待这张审批单")
        solution = await self._solutions.get(task.id, task.solution_version)
        if solution.id != approval.solution_id or solution.status != DECISION_PENDING:
            raise StateConflictError("审批单关联方案不匹配或已处理")
        valid = (
            approval.task_version == task.current_version
            and approval.snapshot_id == task.snapshot_id == solution.snapshot_id
        )
        if valid and self._validate_snapshot is not None:
            valid = await self._validate_snapshot(task)
        target = TaskStatus.APPROVED if action is ApprovalAction.APPROVE else TaskStatus.DESIGNING
        if valid and action is ApprovalAction.REJECT:
            previous = await self._approvals.list_for_task(task.id)
            rejected = sum(
                item.decision == DECISION_REJECTED and item.snapshot_id == task.snapshot_id
                for item in previous
            )
            if rejected >= 2:
                target = TaskStatus.BLOCKED
        if not valid:
            decision = "expired"
            target = TaskStatus.BLOCKED
            comment = "方案基线已变化或快照已过期，请补充信息后重新分析"
        await self._tasks.transition(
            task.task_no,
            target,
            actor_type="user",
            actor_id=approver.external_id,
            approval_id=str(approval.id),
            expected_version=task.version,
            payload={
                "stage": STAGE_SOLUTION_APPROVAL,
                "approval_id": str(approval.id),
                "decision": decision,
                "comment": comment,
                "open_questions": ["已连续驳回三次，请人工确认需求后重新分析"]
                if valid and target == TaskStatus.BLOCKED
                else [],
                "solution_version": approval.solution_version,
            },
        )
        await self._solutions.set_status(solution, decision)
        return await self._approvals.decide(
            approval_id,
            decision=decision,
            approver_id=approver.external_id,
            comment=comment,
        )
