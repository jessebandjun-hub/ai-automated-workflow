"""工具调用审计（docs/02 第 4.6 节）：每次调用写一条记录，allow 与 deny 都写。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models.audit import AuditLog

SENSITIVE_KEYS = frozenset(
    {"token", "access_token", "password", "secret", "authorization", "api_key"}
)
MAX_ARGUMENT_CHARS = 2000
MAX_LIST_ITEMS = 50
MAX_LIST_ITEM_CHARS = 200


@dataclass(frozen=True)
class ToolAuditRecord:
    tool: str
    agent: str
    task_id: str
    project_id: str
    agent_run_id: str
    arguments: dict[str, Any]
    permission_level: str
    decision: str
    error_code: str | None
    result_summary: dict[str, Any]
    execution_time_ms: int
    request_id: str | None = None
    trace_id: str | None = None


class AuditSink(Protocol):
    async def write(self, record: ToolAuditRecord) -> str | None: ...


def sanitize_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """参数脱敏与裁剪：敏感键打码，长字符串与长列表截断。"""
    sanitized: dict[str, Any] = {}
    for key, value in arguments.items():
        if key.lower() in SENSITIVE_KEYS:
            sanitized[key] = "***"
        elif isinstance(value, str):
            sanitized[key] = value[:MAX_ARGUMENT_CHARS]
        elif isinstance(value, bool | int | float) or value is None:
            sanitized[key] = value
        elif isinstance(value, list):
            sanitized[key] = [str(item)[:MAX_LIST_ITEM_CHARS] for item in value[:MAX_LIST_ITEMS]]
        else:
            sanitized[key] = str(value)[:MAX_ARGUMENT_CHARS]
    return sanitized


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


class SqlAuditSink:
    """写入 audit_logs（只增不改）。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def write(self, record: ToolAuditRecord) -> str | None:
        row = AuditLog(
            task_id=_as_uuid(record.task_id),
            project_id=_as_uuid(record.project_id),
            agent_run_id=_as_uuid(record.agent_run_id),
            actor_type="agent",
            actor_id=record.agent,
            action=f"tool.{record.tool}",
            resource_type="tool",
            resource_id=record.tool,
            permission_level=record.permission_level,
            decision=record.decision,
            arguments=record.arguments,
            result_summary=record.result_summary,
            error_code=record.error_code,
            execution_time_ms=record.execution_time_ms,
            trace_id=record.trace_id,
        )
        self._session.add(row)
        await self._session.flush()
        # 失败阶段回滚保存点后，调度器据此恢复已产生的工具审计记录。
        self._session.info.setdefault("stage_audits", []).append(row)
        return str(row.id)
