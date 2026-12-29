"""Agent 执行错误。"""

from __future__ import annotations

from typing import Any

from packages.common.errors import AppError

AGENT_OUTPUT_INVALID = "AGENT_OUTPUT_INVALID"


class AgentOutputInvalidError(AppError):
    """Agent 输出不符合 Schema，且格式错误重试次数已用尽。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(AGENT_OUTPUT_INVALID, message, 502, details=details)
