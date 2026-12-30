"""任务管理请求/响应模型（docs/03 第 3.3 节）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_key: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=256)
    description: str | None = None
    raw_input: str = Field(min_length=1)
    task_type: str | None = Field(default=None, max_length=32)
    priority: str = Field(default="normal", max_length=16)
    source_channel: str = Field(default="api", max_length=32)
    source_event_id: str | None = Field(default=None, max_length=128)
    constraints: list[str] = Field(default_factory=list)


class TaskCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=512)


class TaskResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplement: str = Field(min_length=1, max_length=4000)


class TaskResponse(BaseModel):
    task_id: uuid.UUID
    task_no: str
    project_key: str | None
    project_name: str | None
    title: str
    description: str | None
    task_type: str | None
    priority: str
    status: str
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
    # 当前调用者是否可启动、取消或恢复该任务
    can_operate: bool = False


class TaskEventResponse(BaseModel):
    id: int
    event_type: str
    from_status: str | None
    to_status: str | None
    actor_type: str
    actor_id: str | None
    agent_run_id: uuid.UUID | None
    payload: dict[str, Any]
    trace_id: str | None
    created_at: datetime


class AgentRunResponse(BaseModel):
    run_id: uuid.UUID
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
