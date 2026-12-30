"""Agent 执行记录的内存实现：本地闭环验证与单测使用，不提供持久化。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

RUN_STATUS_RUNNING = "running"
RUN_STATUS_SUCCEEDED = "succeeded"
RUN_STATUS_FAILED = "failed"


@dataclass
class AgentRunRecord:
    """单次 Agent 执行的内存记录，字段与 agent_runs 表对应。"""

    run_id: uuid.UUID
    task_id: uuid.UUID
    task_version: int
    agent_type: str
    stage: str
    prompt_version: str
    snapshot_id: uuid.UUID | None
    attempt: int
    input: dict[str, Any]
    status: str = RUN_STATUS_RUNNING
    model_name: str | None = None
    model_provider: str | None = None
    output: dict[str, Any] | None = None
    token_usage: dict[str, Any] = field(default_factory=dict)
    tool_calls: int = 0
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None


class InMemoryAgentRunStore:
    """满足 AgentRunStore 协议；记录按开始顺序追加，便于验证与断言。"""

    def __init__(self) -> None:
        self._records: dict[uuid.UUID, AgentRunRecord] = {}

    async def begin(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        agent_type: str,
        stage: str,
        prompt_version: str,
        snapshot_id: uuid.UUID | None,
        attempt: int,
        input: dict[str, Any],
    ) -> uuid.UUID:
        run_id = uuid.uuid4()
        self._records[run_id] = AgentRunRecord(
            run_id=run_id,
            task_id=task_id,
            task_version=task_version,
            agent_type=agent_type,
            stage=stage,
            prompt_version=prompt_version,
            snapshot_id=snapshot_id,
            attempt=attempt,
            input=dict(input),
        )
        return run_id

    async def finish(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        model_name: str | None = None,
        model_provider: str | None = None,
        output: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        tool_calls: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        record = self._records[run_id]
        record.status = status
        record.model_name = model_name
        record.model_provider = model_provider
        record.output = output
        record.token_usage = dict(token_usage or {})
        record.tool_calls = tool_calls
        record.error_code = error_code
        record.error_message = error_message
        record.finished_at = datetime.now(UTC)

    @property
    def records(self) -> list[AgentRunRecord]:
        return list(self._records.values())
