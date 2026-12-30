"""任务仓储的内存实现：语义与 TaskService 对齐（状态机、乐观锁、事件、来源去重）。

仅用于无数据库环境的闭环验证与单测，不提供持久化。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from packages.common import context
from packages.common.errors import InvalidArgumentError, NotFoundError, StateConflictError
from services.project.service import (
    CONFIG_STATUS_ACTIVE,
    PROJECT_STATUS_ACTIVE,
    ProjectInfo,
)
from services.task.service import (
    EVENT_STATUS_CHANGED,
    EVENT_TASK_CREATED,
    TASK_NO_PREFIX,
    TASK_NO_START,
    TaskEventInfo,
    TaskInfo,
)
from services.task.state_machine import TaskStatus, ensure_transition, parse_status


class InMemoryTaskRepository:
    """内存任务仓储：任务号连续递增，事件只增不改。"""

    def __init__(self, projects: Mapping[str, ProjectInfo] | None = None) -> None:
        self._projects = dict(projects or {})
        self._tasks: dict[uuid.UUID, TaskInfo] = {}
        self._events: dict[uuid.UUID, list[TaskEventInfo]] = {}
        self._creators: dict[uuid.UUID, dict[str, str]] = {}
        self._by_source: dict[tuple[str, str], uuid.UUID] = {}
        self._task_sequence = TASK_NO_START
        self._event_sequence = 0

    # ------------------------------------------------------------------ 创建与查询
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
    ) -> TaskInfo:
        """创建任务；同一来源事件重复提交时返回既有任务。"""
        if source_event_id is not None:
            existing = self._by_source.get((source_channel, source_event_id))
            if existing is not None:
                return self._tasks[existing]

        project = self._projects.get(project_key) if project_key else None
        if project_key and project is None:
            raise InvalidArgumentError("项目不存在", details={"project_key": project_key})
        if project is not None and (
            project.status != PROJECT_STATUS_ACTIVE or project.config_status != CONFIG_STATUS_ACTIVE
        ):
            raise StateConflictError(
                "项目配置尚未审核生效，不能创建任务",
                details={
                    "project_key": project_key,
                    "status": project.status,
                    "config_status": project.config_status,
                },
            )

        now = datetime.now(UTC)
        self._task_sequence += 1
        budget = project.limits.get("max_token_budget") if project is not None else None
        task = TaskInfo(
            id=uuid.uuid4(),
            task_no=f"{TASK_NO_PREFIX}{self._task_sequence}",
            project_id=project.id if project is not None else None,
            project_key=project.project_key if project is not None else None,
            project_name=project.name if project is not None else None,
            title=title,
            description=description,
            raw_input=raw_input,
            task_type=task_type,
            priority=priority,
            status=TaskStatus.CREATED.value,
            creator_id=None,
            creator_external_id=creator_external_id,
            source_channel=source_channel,
            source_event_id=source_event_id,
            current_version=1,
            solution_version=0,
            snapshot_id=None,
            token_budget=budget if isinstance(budget, int) else None,
            token_used=0,
            cost_amount=Decimal("0"),
            error_message=None,
            version=1,
            created_at=now,
            updated_at=now,
            completed_at=None,
        )
        self._tasks[task.id] = task
        self._events[task.id] = []
        self._creators[task.id] = {"name": creator_name, "platform_role": creator_role}
        if source_event_id is not None:
            self._by_source[(source_channel, source_event_id)] = task.id
        self._append_event(
            task,
            event_type=EVENT_TASK_CREATED,
            from_status=None,
            to_status=task.status,
            actor_type="user",
            actor_id=creator_external_id,
            agent_run_id=None,
            payload={"constraints": constraints} if constraints else {},
        )
        return task

    async def get(self, task_ref: str) -> TaskInfo:
        return self._tasks[self._resolve(task_ref)]

    async def list_events(
        self, task_ref: str, *, after_id: int | None = None, limit: int = 100
    ) -> list[TaskEventInfo]:
        events = self._events[self._resolve(task_ref)]
        if after_id is not None:
            events = [event for event in events if event.id > after_id]
        return events[:limit]

    def creator_of(self, task_ref: str) -> dict[str, str]:
        """创建人姓名与平台角色（内存实现不建 users 行，仅保留供验证）。"""
        return dict(self._creators[self._resolve(task_ref)])

    # ------------------------------------------------------------------ 状态转移与用量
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
    ) -> TaskInfo:
        """校验状态机后转移状态，并写一条状态变更事件。"""
        task = self._tasks[self._resolve(task_ref)]
        current = parse_status(task.status)
        if expected_version is not None and expected_version != task.version:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={
                    "task_no": task.task_no,
                    "status": task.status,
                    "version": task.version,
                },
            )
        ensure_transition(current, target, approval_id=approval_id)

        now = datetime.now(UTC)
        values: dict[str, Any] = {
            "status": target.value,
            "version": task.version + 1,
            "updated_at": now,
        }
        if snapshot_id is not None:
            values["snapshot_id"] = snapshot_id
        if target is TaskStatus.COMPLETED:
            values["completed_at"] = now
        error = (payload or {}).get("error")
        if target is TaskStatus.FAILED and isinstance(error, str):
            values["error_message"] = error

        updated = replace(task, **values)
        self._tasks[task.id] = updated
        self._append_event(
            updated,
            event_type=EVENT_STATUS_CHANGED,
            from_status=task.status,
            to_status=target.value,
            actor_type=actor_type,
            actor_id=actor_id,
            agent_run_id=agent_run_id,
            payload=dict(payload or {}),
        )
        return updated

    async def record_usage(self, task_ref: str, *, tokens: int, cost: Decimal) -> TaskInfo:
        """累计任务级 token 与成本。"""
        task = self._tasks[self._resolve(task_ref)]
        updated = replace(
            task,
            token_used=task.token_used + max(tokens, 0),
            cost_amount=task.cost_amount + cost,
            version=task.version + 1,
            updated_at=datetime.now(UTC),
        )
        self._tasks[task.id] = updated
        return updated

    async def bump_solution_version(
        self, task_ref: str, *, expected_version: int | None = None
    ) -> TaskInfo:
        """方案版本 +1（乐观锁）；任务状态不变。"""
        task = self._tasks[self._resolve(task_ref)]
        if expected_version is not None and expected_version != task.version:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={"task_no": task.task_no, "version": task.version},
            )
        updated = replace(
            task,
            solution_version=task.solution_version + 1,
            version=task.version + 1,
            updated_at=datetime.now(UTC),
        )
        self._tasks[task.id] = updated
        return updated

    async def bind_snapshot(
        self, task_ref: str, *, snapshot_id: uuid.UUID, expected_version: int | None = None
    ) -> TaskInfo:
        """续跑时绑定新快照；任务状态不变。"""
        task = self._tasks[self._resolve(task_ref)]
        if expected_version is not None and expected_version != task.version:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={"task_no": task.task_no, "version": task.version},
            )
        updated = replace(
            task,
            snapshot_id=snapshot_id,
            version=task.version + 1,
            updated_at=datetime.now(UTC),
        )
        self._tasks[task.id] = updated
        return updated

    # ------------------------------------------------------------------ 内部工具
    def _resolve(self, task_ref: str) -> uuid.UUID:
        try:
            task_id = uuid.UUID(task_ref)
        except ValueError:
            for task in self._tasks.values():
                if task.task_no == task_ref:
                    return task.id
            raise NotFoundError("任务不存在", details={"task": task_ref}) from None
        if task_id not in self._tasks:
            raise NotFoundError("任务不存在", details={"task": task_ref})
        return task_id

    def _append_event(
        self,
        task: TaskInfo,
        *,
        event_type: str,
        from_status: str | None,
        to_status: str | None,
        actor_type: str,
        actor_id: str | None,
        agent_run_id: uuid.UUID | None,
        payload: dict[str, Any],
    ) -> None:
        self._event_sequence += 1
        self._events[task.id].append(
            TaskEventInfo(
                id=self._event_sequence,
                task_id=task.id,
                event_type=event_type,
                from_status=from_status,
                to_status=to_status,
                actor_type=actor_type,
                actor_id=actor_id,
                agent_run_id=agent_run_id,
                payload=payload,
                trace_id=context.get_trace_id(),
                created_at=datetime.now(UTC),
            )
        )
