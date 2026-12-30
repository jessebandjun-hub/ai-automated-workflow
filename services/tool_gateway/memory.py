"""工具调用审计的内存实现：本地闭环验证与单测使用，不提供持久化。"""

from __future__ import annotations

import uuid

from services.tool_gateway.audit import ToolAuditRecord


class InMemoryAuditSink:
    """满足 AuditSink 协议；allow 与 deny 记录都保留，供验证与断言。"""

    def __init__(self) -> None:
        self._records: list[ToolAuditRecord] = []

    async def write(self, record: ToolAuditRecord) -> str | None:
        self._records.append(record)
        return f"audit_{uuid.uuid4().hex[:12]}"

    @property
    def records(self) -> list[ToolAuditRecord]:
        return list(self._records)
