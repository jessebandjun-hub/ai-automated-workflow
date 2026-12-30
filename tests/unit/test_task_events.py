"""任务事件流（P2-10）：SSE 帧格式、增量续订、心跳与终态收尾。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from services.task.events import HEARTBEAT_FRAME, format_sse, stream_task_events
from services.task.service import TaskEventInfo


def make_event(event_id: int, *, to_status: str = "analyzing") -> TaskEventInfo:
    return TaskEventInfo(
        id=event_id,
        task_id=uuid.uuid4(),
        event_type="status.changed",
        from_status="created",
        to_status=to_status,
        actor_type="system",
        actor_id="orchestrator",
        agent_run_id=None,
        payload={"stage": "context_loading"},
        trace_id=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


class FakeSource:
    """按调用次数返回预设状态与事件批次。"""

    def __init__(self, *, statuses: list[str], batches: list[list[TaskEventInfo]]) -> None:
        self._statuses = list(statuses)
        self._batches = list(batches)
        self.calls = 0

    async def get_status(self, task_ref: str) -> str:
        return self._statuses[min(self.calls, len(self._statuses) - 1)]

    async def list_events(
        self, task_ref: str, *, after_id: int | None, limit: int
    ) -> list[TaskEventInfo]:
        batch = self._batches[self.calls] if self.calls < len(self._batches) else []
        self.calls += 1
        return [event for event in batch if after_id is None or event.id > after_id][:limit]


def test_format_sse_frame() -> None:
    frame = format_sse(make_event(7))
    lines = frame.split("\n")
    assert lines[0] == "id: 7"
    assert lines[1] == "event: status.changed"
    assert frame.endswith("\n\n")

    data = json.loads(lines[2].removeprefix("data: "))
    assert data["to_status"] == "analyzing"
    assert data["payload"] == {"stage": "context_loading"}
    assert data["agent_run_id"] is None


async def test_stream_pushes_events_and_stops_on_terminal_status() -> None:
    source = FakeSource(
        statuses=["analyzing", "completed"],
        batches=[[make_event(1), make_event(2)], [make_event(3, to_status="completed")]],
    )

    frames = [
        frame
        async for frame in stream_task_events(
            source, task_ref="TASK-1001", poll_interval=0.0, heartbeat_seconds=999.0
        )
    ]

    assert [frame.split("\n")[0] for frame in frames] == ["id: 1", "id: 2", "id: 3"]


async def test_stream_resumes_from_last_event_id() -> None:
    source = FakeSource(statuses=["completed"], batches=[[make_event(1), make_event(2)]])

    frames = [
        frame
        async for frame in stream_task_events(
            source, task_ref="TASK-1001", after_id=1, poll_interval=0.0
        )
    ]

    assert [frame.split("\n")[0] for frame in frames] == ["id: 2"]


async def test_stream_emits_heartbeat_until_deadline() -> None:
    source = FakeSource(statuses=["analyzing"], batches=[[]])

    frames = [
        frame
        async for frame in stream_task_events(
            source,
            task_ref="TASK-1001",
            poll_interval=0.0,
            heartbeat_seconds=0.0,
            max_seconds=0.05,
        )
    ]

    assert frames
    assert all(frame == HEARTBEAT_FRAME for frame in frames)
