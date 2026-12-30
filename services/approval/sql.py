"""审批单与方案版本的 SQL 实现：approvals 与 solutions 表（docs/03 第 2.9/2.10 节）。

approvals 表没有任务版本、方案版本、快照与申请人的独立列，这些绑定信息写入 scope JSONB；
审批人落 users.id（外部身份不存在时创建占位用户）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.errors import NotFoundError, StateConflictError
from packages.db.models.agent import Solution
from packages.db.models.approval import Approval
from packages.db.models.user import User
from services.approval.repository import (
    DECISION_PENDING,
    SOLUTION_STATUS_PENDING,
    ApprovalInfo,
    SolutionInfo,
)


def _parse_id(approval_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(approval_id)
    except ValueError:
        raise NotFoundError("审批单不存在", details={"approval_id": approval_id}) from None


def _optional_int(value: Any) -> int | None:
    return int(value) if isinstance(value, int) else None


def _optional_uuid(value: Any) -> uuid.UUID | None:
    return uuid.UUID(value) if isinstance(value, str) else None


def _to_solution(row: Solution) -> SolutionInfo:
    return SolutionInfo(
        id=row.id,
        task_id=row.task_id,
        version=row.version,
        agent_run_id=row.agent_run_id,
        snapshot_id=row.snapshot_id,
        content=dict(row.content),
        context_snapshot=dict(row.context_snapshot),
        confidence=float(row.confidence) if row.confidence is not None else None,
        risk_level=row.risk_level,
        status=row.status,
        created_at=row.created_at,
    )


def _to_approval(row: Approval, approver: User | None) -> ApprovalInfo:
    scope = dict(row.scope or {})
    return ApprovalInfo(
        id=row.id,
        task_id=row.task_id,
        task_version=int(scope.get("task_version", 0)),
        approval_type=row.approval_type,
        solution_id=row.solution_id,
        solution_version=_optional_int(scope.get("solution_version")),
        snapshot_id=_optional_uuid(scope.get("snapshot_id")),
        decision=row.decision or DECISION_PENDING,
        requester_id=str(scope.get("requester_id", "")),
        approver_id=approver.external_id if approver is not None else None,
        comment=row.comment,
        idempotency_key=row.idempotency_key,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


class SqlSolutionRepository:
    """基于 solutions 表的方案版本仓储；版本唯一约束由数据库兜底。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, task_id: uuid.UUID, version: int) -> SolutionInfo:
        row = await self._session.scalar(
            select(Solution).where(Solution.task_id == task_id, Solution.version == version)
        )
        if row is None:
            raise NotFoundError("方案版本不存在")
        return _to_solution(row)

    async def set_status(self, solution: SolutionInfo, status: str) -> None:
        row = await self._session.scalar(
            select(Solution)
            .where(Solution.id == solution.id, Solution.status == SOLUTION_STATUS_PENDING)
            .with_for_update()
        )
        if row is None:
            raise StateConflictError("方案已处理")
        row.status = status
        await self._session.flush()

    async def create(
        self,
        *,
        task_id: uuid.UUID,
        version: int,
        agent_run_id: uuid.UUID | None,
        snapshot_id: uuid.UUID,
        content: dict[str, Any],
        context_snapshot: dict[str, Any],
        confidence: float | None,
        risk_level: str | None,
    ) -> SolutionInfo:
        row = Solution(
            task_id=task_id,
            version=version,
            agent_run_id=agent_run_id,
            snapshot_id=snapshot_id,
            content=content,
            context_snapshot=context_snapshot,
            confidence=Decimal(str(confidence)) if confidence is not None else None,
            risk_level=risk_level,
            status=SOLUTION_STATUS_PENDING,
        )
        self._session.add(row)
        await self._session.flush()
        # created_at 为服务端默认值，刷新后才有值可返回
        await self._session.refresh(row)
        return _to_solution(row)


class SqlApprovalRepository:
    """基于 approvals 表的审批单仓储；幂等键唯一约束是并发下的兜底。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        approval_type: str,
        solution_id: uuid.UUID,
        solution_version: int,
        snapshot_id: uuid.UUID,
        requester_id: str,
        idempotency_key: str,
    ) -> ApprovalInfo:
        existing = await self._find_by_key(idempotency_key)
        if existing is not None:
            return existing

        row = Approval(
            task_id=task_id,
            approval_type=approval_type,
            solution_id=solution_id,
            decision=DECISION_PENDING,
            scope={
                "task_version": task_version,
                "solution_version": solution_version,
                "snapshot_id": str(snapshot_id),
                "requester_id": requester_id,
            },
            idempotency_key=idempotency_key,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
        except IntegrityError:
            # 并发下唯一索引兜底：回滚保存点后返回既有审批单
            existing = await self._find_by_key(idempotency_key)
            if existing is None:
                raise
            return existing

        await self._session.refresh(row)
        return _to_approval(row, None)

    async def get(self, approval_id: str) -> ApprovalInfo:
        key = _parse_id(approval_id)
        row = (await self._session.execute(self._joined().where(Approval.id == key))).one_or_none()
        if row is None:
            raise NotFoundError("审批单不存在", details={"approval_id": approval_id})
        return _to_approval(row[0], row[1])

    async def list_for_task(self, task_id: uuid.UUID) -> list[ApprovalInfo]:
        statement = self._joined().where(Approval.task_id == task_id).order_by(Approval.created_at)
        rows = (await self._session.execute(statement)).all()
        return [_to_approval(row[0], row[1]) for row in rows]

    async def decide(
        self,
        approval_id: str,
        *,
        decision: str,
        approver_id: str,
        comment: str | None,
    ) -> ApprovalInfo:
        key = _parse_id(approval_id)
        row = await self._session.get(Approval, key)
        if row is None:
            raise NotFoundError("审批单不存在", details={"approval_id": approval_id})
        if row.decision != DECISION_PENDING:
            raise StateConflictError(
                "审批单已处理",
                details={"approval_id": approval_id, "decision": row.decision},
            )

        row.decision = decision
        row.approver_id = await self._ensure_user(approver_id)
        row.comment = comment
        row.decided_at = datetime.now(UTC)
        await self._session.flush()
        return await self.get(approval_id)

    def _joined(self) -> Any:
        return select(Approval, User).outerjoin(User, User.id == Approval.approver_id)

    async def _find_by_key(self, idempotency_key: str) -> ApprovalInfo | None:
        row = (
            await self._session.execute(
                self._joined().where(Approval.idempotency_key == idempotency_key)
            )
        ).one_or_none()
        return None if row is None else _to_approval(row[0], row[1])

    async def _ensure_user(self, external_id: str) -> uuid.UUID:
        row = (
            await self._session.execute(select(User).where(User.external_id == external_id))
        ).scalar_one_or_none()
        if row is None:
            row = User(external_id=external_id, name=external_id)
            self._session.add(row)
            await self._session.flush()
        return row.id
