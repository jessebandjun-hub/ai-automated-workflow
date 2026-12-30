"""审批单与方案版本的内存实现：语义与 SQL 实现对齐（幂等键去重、仅待审批单可决策）。

仅用于无数据库环境的闭环验证与单测，不提供持久化。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from packages.common.errors import NotFoundError, StateConflictError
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


class InMemorySolutionRepository:
    """内存方案版本仓储：同一任务版本号唯一。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[uuid.UUID, int], SolutionInfo] = {}

    async def get(self, task_id: uuid.UUID, version: int) -> SolutionInfo:
        row = self._rows.get((task_id, version))
        if row is None:
            raise NotFoundError("方案版本不存在")
        return row

    async def set_status(self, solution: SolutionInfo, status: str) -> None:
        current = await self.get(solution.task_id, solution.version)
        if current.id != solution.id or current.status != SOLUTION_STATUS_PENDING:
            raise StateConflictError("方案已处理")
        self._rows[solution.task_id, solution.version] = replace(current, status=status)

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
        key = (task_id, version)
        if key in self._rows:
            raise StateConflictError(
                "方案版本已存在",
                details={"task_id": str(task_id), "version": version},
            )
        row = SolutionInfo(
            id=uuid.uuid4(),
            task_id=task_id,
            version=version,
            agent_run_id=agent_run_id,
            snapshot_id=snapshot_id,
            content=dict(content),
            context_snapshot=dict(context_snapshot),
            confidence=confidence,
            risk_level=risk_level,
            status=SOLUTION_STATUS_PENDING,
            created_at=datetime.now(UTC),
        )
        self._rows[key] = row
        return row


class InMemoryApprovalRepository:
    """内存审批单仓储：按幂等键去重，重复创建返回既有审批单。"""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, ApprovalInfo] = {}
        self._by_key: dict[str, uuid.UUID] = {}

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
        existing = self._by_key.get(idempotency_key)
        if existing is not None:
            return self._rows[existing]

        row = ApprovalInfo(
            id=uuid.uuid4(),
            task_id=task_id,
            task_version=task_version,
            approval_type=approval_type,
            solution_id=solution_id,
            solution_version=solution_version,
            snapshot_id=snapshot_id,
            decision=DECISION_PENDING,
            requester_id=requester_id,
            approver_id=None,
            comment=None,
            idempotency_key=idempotency_key,
            created_at=datetime.now(UTC),
            decided_at=None,
        )
        self._rows[row.id] = row
        self._by_key[idempotency_key] = row.id
        return row

    async def get(self, approval_id: str) -> ApprovalInfo:
        row = self._rows.get(_parse_id(approval_id))
        if row is None:
            raise NotFoundError("审批单不存在", details={"approval_id": approval_id})
        return row

    async def list_for_task(self, task_id: uuid.UUID) -> list[ApprovalInfo]:
        rows = [row for row in self._rows.values() if row.task_id == task_id]
        return sorted(rows, key=lambda row: row.created_at)

    async def decide(
        self,
        approval_id: str,
        *,
        decision: str,
        approver_id: str,
        comment: str | None,
    ) -> ApprovalInfo:
        row = await self.get(approval_id)
        if row.decision != DECISION_PENDING:
            raise StateConflictError(
                "审批单已处理",
                details={"approval_id": approval_id, "decision": row.decision},
            )
        updated = replace(
            row,
            decision=decision,
            approver_id=approver_id,
            comment=comment,
            decided_at=datetime.now(UTC),
        )
        self._rows[row.id] = updated
        return updated
