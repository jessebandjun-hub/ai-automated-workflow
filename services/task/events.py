"""任务事件流（P2-10，docs/03 第 3.3 节）。

按事件 ID 增量轮询 task_events 并输出 SSE 帧：支持 Last-Event-ID 续订、心跳与终态收尾。
事件源以协议注入；SQL 实现每次轮询使用独立会话（请求会话在响应开始后不可再用）。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any, Protocol

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.db.models.task import Task, TaskEvent
from services.task.service import TaskEventInfo, _to_event
from services.task.state_machine import TERMINAL_STATUSES, parse_status

SSE_MEDIA_TYPE = "text/event-stream"
DEFAULT_POLL_INTERVAL = 1.0
DEFAULT_HEARTBEAT_SECONDS = 15.0
DEFAULT_MAX_SECONDS = 900.0
EVENT_BATCH_SIZE = 200
HEARTBEAT_FRAME = ": ping\n\n"


class TaskEventSource(Protocol):
    """事件源：任务状态与增量事件。"""

    async def poll(
        self, task_ref: str, *, after_id: int | None, limit: int
    ) -> tuple[str, list[TaskEventInfo]]: ...


class SqlTaskEventSource:
    """以已鉴权的 task_no 查询 task_events，每次轮询只执行一个 SQL。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def poll(
        self, task_ref: str, *, after_id: int | None, limit: int
    ) -> tuple[str, list[TaskEventInfo]]:
        # 状态与增量事件来自同一数据库快照；无新事件也会返回任务状态。
        predicate = and_(TaskEvent.task_id == Task.id, TaskEvent.id > (after_id or 0))
        statement = (
            select(Task.status, TaskEvent)
            .outerjoin(TaskEvent, predicate)
            .where(Task.task_no == task_ref)
            .order_by(TaskEvent.id)
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
            if not rows:
                return "cancelled", []
            return rows[0][0], [_to_event(event) for _, event in rows if event is not None]


def format_sse(event: TaskEventInfo) -> str:
    """SSE 帧：id 用于续订，event 为事件类型，data 为 JSON。"""
    payload: dict[str, Any] = {
        "id": event.id,
        "task_id": str(event.task_id),
        "event_type": event.event_type,
        "from_status": event.from_status,
        "to_status": event.to_status,
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "agent_run_id": str(event.agent_run_id) if event.agent_run_id is not None else None,
        "payload": event.payload,
        "trace_id": event.trace_id,
        "created_at": event.created_at.isoformat(),
    }
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return f"id: {event.id}\nevent: {event.event_type}\ndata: {data}\n\n"


async def stream_task_events(
    source: TaskEventSource,
    *,
    task_ref: str,
    after_id: int | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> AsyncIterator[str]:
    """持续推送新事件；任务进入终态（且事件已排空）或超过最长时长后结束。"""
    deadline = time.monotonic() + max_seconds
    last_id = after_id
    last_beat = time.monotonic()

    while time.monotonic() < deadline:
        status, events = await source.poll(task_ref, after_id=last_id, limit=EVENT_BATCH_SIZE)
        for event in events:
            yield format_sse(event)
            last_id = event.id

        drained = len(events) < EVENT_BATCH_SIZE
        if drained and parse_status(status) in TERMINAL_STATUSES:
            return
        if not drained:
            # 仍有积压事件：立即继续，不等待
            continue

        now = time.monotonic()
        if now - last_beat >= heartbeat_seconds:
            yield HEARTBEAT_FRAME
            last_beat = now
        await asyncio.sleep(poll_interval)
