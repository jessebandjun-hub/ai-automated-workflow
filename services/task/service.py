"""任务服务：创建、查询、状态转移与事件记录（docs/01 第 5.2 节，docs/03 第 2.5/2.7 节）。

状态转移统一走本服务：乐观锁（status + version）保证并发只有一个成功，
每次转移在同一事务内写 task_events；写接口的 audit_logs 由审计中间件记录。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Integer, func, or_, select, text, update
from sqlalchemy import cast as sa_cast
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.common import context
from packages.common.errors import InvalidArgumentError, NotFoundError, StateConflictError
from packages.db.models.agent import AgentRun
from packages.db.models.project import Project, ProjectMember
from packages.db.models.task import Task, TaskEvent
from packages.db.models.user import User
from services.project.service import CONFIG_STATUS_ACTIVE, PROJECT_STATUS_ACTIVE
from services.task.state_machine import (
    TaskAction,
    TaskStatus,
    ensure_transition,
    parse_status,
    target_for_action,
)

TASK_NO_PREFIX = "TASK-"
TASK_NO_START = 1000
EVENT_TASK_CREATED = "task.created"
EVENT_STATUS_CHANGED = "status.changed"


@dataclass(frozen=True)
class TaskInfo:
    id: uuid.UUID
    task_no: str
    project_id: uuid.UUID | None
    project_key: str | None
    project_name: str | None
    title: str
    description: str | None
    raw_input: str
    task_type: str | None
    priority: str
    status: str
    creator_id: uuid.UUID | None
    creator_external_id: str | None
    source_channel: str
    source_event_id: str | None
    current_version: int
    solution_version: int
    snapshot_id: uuid.UUID | None
    token_budget: int | None
    token_used: int
    cost_amount: Decimal
    error_message: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True)
class TaskEventInfo:
    id: int
    task_id: uuid.UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    actor_type: str
    actor_id: str | None
    agent_run_id: uuid.UUID | None
    payload: dict[str, Any]
    trace_id: str | None
    created_at: datetime


@dataclass(frozen=True)
class AgentRunInfo:
    id: uuid.UUID
    task_id: uuid.UUID
    task_version: int
    agent_type: str
    stage: str
    model_name: str | None
    model_provider: str | None
    prompt_version: str | None
    snapshot_id: uuid.UUID | None
    status: str
    attempt: int
    input: dict[str, Any]
    output: dict[str, Any] | None
    token_usage: dict[str, Any]
    tool_calls: int
    error_code: str | None
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None


def _to_info(task: Task, project: Project | None, creator: User | None) -> TaskInfo:
    return TaskInfo(
        id=task.id,
        task_no=task.task_no,
        project_id=task.project_id,
        project_key=project.project_key if project is not None else None,
        project_name=project.name if project is not None else None,
        title=task.title,
        description=task.description,
        raw_input=task.raw_input,
        task_type=task.task_type,
        priority=task.priority,
        status=task.status,
        creator_id=task.creator_id,
        creator_external_id=creator.external_id if creator is not None else None,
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
    )


def _to_event(row: TaskEvent) -> TaskEventInfo:
    return TaskEventInfo(
        id=row.id,
        task_id=row.task_id,
        event_type=row.event_type,
        from_status=row.from_status,
        to_status=row.to_status,
        actor_type=row.actor_type,
        actor_id=row.actor_id,
        agent_run_id=row.agent_run_id,
        payload=dict(row.payload),
        trace_id=row.trace_id,
        created_at=row.created_at,
    )


def _to_run(row: AgentRun) -> AgentRunInfo:
    return AgentRunInfo(
        id=row.id,
        task_id=row.task_id,
        task_version=row.task_version,
        agent_type=row.agent_type,
        stage=row.stage,
        model_name=row.model_name,
        model_provider=row.model_provider,
        prompt_version=row.prompt_version,
        snapshot_id=row.snapshot_id,
        status=row.status,
        attempt=row.attempt,
        input=dict(row.input),
        output=dict(row.output) if row.output is not None else None,
        token_usage=dict(row.token_usage),
        tool_calls=row.tool_calls,
        error_code=row.error_code,
        error_message=row.error_message,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


class TaskService:
    """任务读写与状态转移；权限判定由调用方（路由层）负责。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------ 查询
    async def get(self, task_ref: str) -> TaskInfo:
        task, project, creator = await self._load(task_ref)
        return _to_info(task, project, creator)

    async def list_tasks(
        self,
        *,
        external_id: str,
        is_platform_admin: bool,
        project_key: str | None = None,
        status: str | None = None,
        creator_external_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[TaskInfo], int]:
        """任务列表：平台管理员看全部，其余用户看自己参与的项目与本人创建的任务。"""
        statement = self._joined()
        if project_key:
            statement = statement.where(Project.project_key == project_key)
        if status:
            statement = statement.where(Task.status == status)
        if creator_external_id:
            statement = statement.where(User.external_id == creator_external_id)
        if not is_platform_admin:
            member_projects = (
                select(ProjectMember.project_id)
                .join(User, User.id == ProjectMember.user_id)
                .where(User.external_id == external_id)
            )
            statement = statement.where(
                or_(Task.project_id.in_(member_projects), User.external_id == external_id)
            )

        total = await self._session.scalar(select(func.count()).select_from(statement.subquery()))
        rows = (
            await self._session.execute(
                statement.order_by(Task.created_at.desc()).limit(limit).offset(offset)
            )
        ).all()
        return [_to_info(row[0], row[1], row[2]) for row in rows], int(total or 0)

    async def list_events(
        self, task_ref: str, *, after_id: int | None = None, limit: int = 100
    ) -> list[TaskEventInfo]:
        task, _, _ = await self._load(task_ref)
        statement = select(TaskEvent).where(TaskEvent.task_id == task.id)
        if after_id is not None:
            statement = statement.where(TaskEvent.id > after_id)
        rows = (
            await self._session.execute(statement.order_by(TaskEvent.id).limit(limit))
        ).scalars()
        return [_to_event(row) for row in rows]

    async def list_runs(self, task_ref: str) -> list[AgentRunInfo]:
        task, _, _ = await self._load(task_ref)
        rows = (
            await self._session.execute(
                select(AgentRun).where(AgentRun.task_id == task.id).order_by(AgentRun.started_at)
            )
        ).scalars()
        return [_to_run(row) for row in rows]

    async def get_run(self, task_ref: str, run_id: uuid.UUID) -> AgentRunInfo:
        task, _, _ = await self._load(task_ref)
        row = (
            await self._session.execute(
                select(AgentRun).where(AgentRun.id == run_id, AgentRun.task_id == task.id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Agent Run 不存在", details={"run_id": str(run_id)})
        return _to_run(row)

    # ------------------------------------------------------------------ 创建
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
        """创建任务；同一来源事件重复提交时返回既有任务，不产生重复任务。"""

        def existing_task(row: tuple[Task, Project | None, User | None]) -> TaskInfo:
            info = _to_info(*row)
            if info.creator_external_id != creator_external_id or info.project_key != project_key:
                raise StateConflictError("该来源事件已关联其他任务")
            return info

        if source_event_id:
            existing = await self._load_by_source(source_channel, source_event_id)
            if existing is not None:
                return existing_task(existing)

        project = await self._require_effective_project(project_key) if project_key else None
        creator = await self._ensure_user(
            creator_external_id, name=creator_name, platform_role=creator_role
        )
        budget = project.limits.get("max_token_budget") if project is not None else None

        task = Task(
            task_no=await self._next_task_no(),
            project_id=project.id if project is not None else None,
            title=title,
            description=description,
            raw_input=raw_input,
            task_type=task_type,
            priority=priority,
            status=TaskStatus.CREATED.value,
            creator_id=creator.id,
            source_channel=source_channel,
            source_event_id=source_event_id,
            token_budget=budget if isinstance(budget, int) else None,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(task)
                await self._session.flush()
        except IntegrityError:
            # 并发下唯一索引兜底：回滚保存点后返回既有任务
            if not source_event_id:
                raise
            existing = await self._load_by_source(source_channel, source_event_id)
            if existing is None:
                raise
            return existing_task(existing)

        self._session.add(
            TaskEvent(
                task_id=task.id,
                event_type=EVENT_TASK_CREATED,
                from_status=None,
                to_status=task.status,
                actor_type="user",
                actor_id=creator_external_id,
                payload={"constraints": constraints} if constraints else {},
                trace_id=context.get_trace_id(),
            )
        )
        await self._session.flush()
        await self._session.refresh(task)
        return _to_info(task, project, creator)

    # ------------------------------------------------------------------ 状态转移
    async def start(self, task_ref: str, *, actor_type: str, actor_id: str | None) -> TaskInfo:
        return await self._apply_action(
            task_ref, TaskAction.START, actor_type=actor_type, actor_id=actor_id, payload={}
        )

    async def cancel(
        self, task_ref: str, *, actor_type: str, actor_id: str | None, reason: str | None = None
    ) -> TaskInfo:
        payload = {"reason": reason} if reason else {}
        return await self._apply_action(
            task_ref, TaskAction.CANCEL, actor_type=actor_type, actor_id=actor_id, payload=payload
        )

    async def resume(
        self, task_ref: str, *, actor_type: str, actor_id: str | None, supplement: str
    ) -> TaskInfo:
        return await self._apply_action(
            task_ref,
            TaskAction.RESUME,
            actor_type=actor_type,
            actor_id=actor_id,
            payload={"supplement": supplement},
        )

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
        """通用状态转移（编排器与状态机驱动方使用）：校验状态机后乐观锁更新并写事件。"""
        task, project, creator = await self._load(task_ref)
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
        return await self._transition(
            task,
            project,
            creator,
            target,
            actor_type=actor_type,
            actor_id=actor_id,
            payload=dict(payload or {}),
            agent_run_id=agent_run_id,
            snapshot_id=snapshot_id,
        )

    async def record_usage(self, task_ref: str, *, tokens: int, cost: Decimal) -> TaskInfo:
        """累计任务级 token 与成本（乐观锁）。"""
        task, project, creator = await self._load(task_ref)
        result = cast(
            "CursorResult[Any]",
            await self._session.execute(
                update(Task)
                .where(Task.id == task.id, Task.version == task.version)
                .values(
                    token_used=Task.token_used + max(tokens, 0),
                    cost_amount=Task.cost_amount + cost,
                    version=Task.version + 1,
                    updated_at=func.now(),
                )
                .execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={"task_no": task.task_no, "version": task.version},
            )
        await self._session.refresh(task)
        return _to_info(task, project, creator)

    async def bump_solution_version(
        self, task_ref: str, *, expected_version: int | None = None
    ) -> TaskInfo:
        """方案版本 +1（乐观锁）；任务状态不变。"""
        task, project, creator = await self._load(task_ref)
        version = task.version if expected_version is None else expected_version
        result = cast(
            "CursorResult[Any]",
            await self._session.execute(
                update(Task)
                .where(
                    Task.id == task.id, Task.version == version, Task.status == TaskStatus.DESIGNING
                )
                .values(
                    solution_version=Task.solution_version + 1,
                    version=version + 1,
                    updated_at=func.now(),
                )
                .execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={"task_no": task.task_no, "version": task.version},
            )
        await self._session.refresh(task)
        return _to_info(task, project, creator)

    async def bind_snapshot(
        self, task_ref: str, *, snapshot_id: uuid.UUID, expected_version: int | None = None
    ) -> TaskInfo:
        """续跑时绑定新快照（乐观锁）；任务状态不变。"""
        task, project, creator = await self._load(task_ref)
        version = task.version if expected_version is None else expected_version
        result = cast(
            "CursorResult[Any]",
            await self._session.execute(
                update(Task)
                .where(Task.id == task.id, Task.version == version)
                .values(
                    snapshot_id=snapshot_id,
                    version=version + 1,
                    updated_at=func.now(),
                )
                .execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={"task_no": task.task_no, "version": task.version},
            )
        await self._session.refresh(task)
        return _to_info(task, project, creator)

    async def _apply_action(
        self,
        task_ref: str,
        action: TaskAction,
        *,
        actor_type: str,
        actor_id: str | None,
        payload: dict[str, Any],
    ) -> TaskInfo:
        task, project, creator = await self._load(task_ref)
        current = parse_status(task.status)
        target = target_for_action(action, current)
        ensure_transition(current, target)
        return await self._transition(
            task,
            project,
            creator,
            target,
            actor_type=actor_type,
            actor_id=actor_id,
            payload=payload,
        )

    async def _transition(
        self,
        task: Task,
        project: Project | None,
        creator: User | None,
        target: TaskStatus,
        *,
        actor_type: str,
        actor_id: str | None,
        payload: dict[str, Any],
        agent_run_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
    ) -> TaskInfo:
        values: dict[str, Any] = {
            "status": target.value,
            "version": task.version + 1,
            "updated_at": func.now(),
        }
        if task.status == TaskStatus.BLOCKED and target is TaskStatus.ANALYZING:
            # 历史快照仍保留。空绑定表示下一阶段必须重建上下文。
            values["snapshot_id"] = None
            if project is not None:
                budget = project.limits.get("max_token_budget")
                if isinstance(budget, int):
                    values["token_budget"] = budget
        if target is TaskStatus.COMPLETED:
            values["completed_at"] = func.now()
        if snapshot_id is not None:
            values["snapshot_id"] = snapshot_id
        error = payload.get("error")
        if target is TaskStatus.FAILED and isinstance(error, str):
            values["error_message"] = error

        result = cast(
            "CursorResult[Any]",
            await self._session.execute(
                update(Task)
                .where(
                    Task.id == task.id,
                    Task.status == task.status,
                    Task.version == task.version,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            raise StateConflictError(
                "任务状态已被并发修改，请重试",
                details={
                    "task_no": task.task_no,
                    "status": task.status,
                    "version": task.version,
                },
            )

        self._session.add(
            TaskEvent(
                task_id=task.id,
                event_type=EVENT_STATUS_CHANGED,
                from_status=task.status,
                to_status=target.value,
                actor_type=actor_type,
                actor_id=actor_id,
                agent_run_id=agent_run_id,
                payload=payload,
                trace_id=context.get_trace_id(),
            )
        )
        await self._session.flush()
        await self._session.refresh(task)
        return _to_info(task, project, creator)

    # ------------------------------------------------------------------ 内部工具
    def _joined(self) -> Any:
        return (
            select(Task, Project, User)
            .outerjoin(Project, Project.id == Task.project_id)
            .outerjoin(User, User.id == Task.creator_id)
        )

    async def _load(self, task_ref: str) -> tuple[Task, Project | None, User | None]:
        statement = self._joined()
        try:
            task_id = uuid.UUID(task_ref)
        except ValueError:
            statement = statement.where(Task.task_no == task_ref)
        else:
            statement = statement.where(Task.id == task_id)

        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            raise NotFoundError("任务不存在", details={"task": task_ref})
        return row[0], row[1], row[2]

    async def _load_by_source(
        self, source_channel: str, source_event_id: str
    ) -> tuple[Task, Project | None, User | None] | None:
        statement = self._joined().where(
            Task.source_channel == source_channel,
            Task.source_event_id == source_event_id,
        )
        row = (await self._session.execute(statement)).one_or_none()
        return None if row is None else (row[0], row[1], row[2])

    async def _require_effective_project(self, project_key: str) -> Project:
        project = (
            await self._session.execute(select(Project).where(Project.project_key == project_key))
        ).scalar_one_or_none()
        if project is None:
            raise InvalidArgumentError("项目不存在", details={"project_key": project_key})
        if project.status != PROJECT_STATUS_ACTIVE or project.config_status != CONFIG_STATUS_ACTIVE:
            raise StateConflictError(
                "项目配置尚未审核生效，不能创建任务",
                details={
                    "project_key": project_key,
                    "status": project.status,
                    "config_status": project.config_status,
                },
            )
        return project

    async def _ensure_user(self, external_id: str, *, name: str, platform_role: str) -> User:
        row = (
            await self._session.execute(select(User).where(User.external_id == external_id))
        ).scalar_one_or_none()
        if row is None:
            row = User(external_id=external_id, name=name, platform_role=platform_role)
            self._session.add(row)
            await self._session.flush()
        return row

    async def _next_task_no(self) -> str:
        """TASK-1001 起的连续编号；事务级咨询锁串行化，避免唯一约束冲突。"""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('eda.tasks.task_no'))")
        )
        current = await self._session.scalar(
            select(
                func.max(
                    sa_cast(
                        func.nullif(func.regexp_replace(Task.task_no, r"\D", "", "g"), ""),
                        Integer,
                    )
                )
            )
        )
        return f"{TASK_NO_PREFIX}{(int(current) if current else TASK_NO_START) + 1}"
