"""任务持久化协议（docs/01 第 5.2 节）。

编排器只依赖本协议，不直接依赖数据库会话：内存实现见 services/task/memory.py，
用于无 PostgreSQL 环境的闭环验证与单测；SQL 适配待数据库可用后补齐
（TaskService 需暴露通用 transition 与用量累计）。
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Protocol

from services.task.service import TaskEventInfo, TaskInfo
from services.task.state_machine import TaskStatus


class TaskRepository(Protocol):
    """任务读写与状态转移；每次转移必须校验状态机并写事件。"""

    async def create(
        self,
        *,
        project_key: str | None,
        title: str,
        description: str | None,
        raw_input: str,
        task_type: str | None,
        priority: str,
        source_channel: str,
        source_event_id: str | None,
        constraints: list[str],
        creator_external_id: str,
        creator_name: str,
        creator_role: str,
    ) -> TaskInfo: ...

    async def get(self, task_ref: str) -> TaskInfo: ...

    async def transition(
        self,
        task_ref: str,
        target: TaskStatus,
        *,
        actor_type: str,
        actor_id: str | None = None,
        agent_run_id: uuid.UUID | None = None,
        approval_id: str | None = None,
        snapshot_id: uuid.UUID | None = None,
        expected_version: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> TaskInfo: ...

    async def record_usage(self, task_ref: str, *, tokens: int, cost: Decimal) -> TaskInfo: ...

    async def bump_solution_version(
        self, task_ref: str, *, expected_version: int | None = None
    ) -> TaskInfo: ...

    async def bind_snapshot(
        self, task_ref: str, *, snapshot_id: uuid.UUID, expected_version: int | None = None
    ) -> TaskInfo: ...

    async def list_events(
        self, task_ref: str, *, after_id: int | None = None, limit: int = 100
    ) -> list[TaskEventInfo]: ...
