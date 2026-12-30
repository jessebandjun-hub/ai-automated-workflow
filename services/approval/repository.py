"""审批单与方案版本的持久化协议（docs/03 第 2.9/2.10 节，docs/05 P3-2/P3-4）。

编排与审批服务只依赖本协议：内存实现见 services/approval/memory.py（无 PostgreSQL 的闭环验证），
SQL 实现见 services/approval/sql.py。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

APPROVAL_TYPE_SOLUTION = "solution"
DECISION_PENDING = "pending"
DECISION_APPROVED = "approved"
DECISION_REJECTED = "rejected"
SOLUTION_STATUS_PENDING = "pending"


@dataclass(frozen=True)
class SolutionInfo:
    """技术方案版本：方案正文、所依据的上下文快照与风险等级。"""

    id: uuid.UUID
    task_id: uuid.UUID
    version: int
    agent_run_id: uuid.UUID | None
    snapshot_id: uuid.UUID
    content: dict[str, Any]
    context_snapshot: dict[str, Any]
    confidence: float | None
    risk_level: str | None
    status: str
    created_at: datetime


@dataclass(frozen=True)
class ApprovalInfo:
    """审批单：绑定任务版本、方案版本与上下文快照。"""

    id: uuid.UUID
    task_id: uuid.UUID
    task_version: int
    approval_type: str
    solution_id: uuid.UUID | None
    solution_version: int | None
    snapshot_id: uuid.UUID | None
    decision: str
    requester_id: str
    approver_id: str | None
    comment: str | None
    idempotency_key: str
    created_at: datetime
    decided_at: datetime | None


class SolutionRepository(Protocol):
    """方案版本：同一任务版本号唯一（uq_solutions_task_version）。"""

    async def get(self, task_id: uuid.UUID, version: int) -> SolutionInfo: ...

    async def set_status(self, solution: SolutionInfo, status: str) -> None: ...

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
    ) -> SolutionInfo: ...


class ApprovalRepository(Protocol):
    """审批单读写：创建按幂等键去重，只有待审批单可以被决策。"""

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
    ) -> ApprovalInfo: ...

    async def get(self, approval_id: str) -> ApprovalInfo: ...

    async def list_for_task(self, task_id: uuid.UUID) -> list[ApprovalInfo]: ...

    async def decide(
        self,
        approval_id: str,
        *,
        decision: str,
        approver_id: str,
        comment: str | None,
    ) -> ApprovalInfo: ...
