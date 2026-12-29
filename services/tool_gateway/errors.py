"""工具网关错误码（docs/02 第 4.4 节）。"""

from __future__ import annotations

from typing import Any

INVALID_ARGUMENT = "INVALID_ARGUMENT"
TOOL_NOT_ALLOWED = "TOOL_NOT_ALLOWED"
PERMISSION_DENIED = "PERMISSION_DENIED"
PATH_NOT_AUTHORIZED = "PATH_NOT_AUTHORIZED"
SNAPSHOT_MISMATCH = "SNAPSHOT_MISMATCH"
APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
RATE_LIMITED = "RATE_LIMITED"
TIMEOUT = "TIMEOUT"
SANDBOX_ERROR = "SANDBOX_ERROR"
INDEX_NOT_READY = "INDEX_NOT_READY"
UPSTREAM_ERROR = "UPSTREAM_ERROR"
RESULT_TOO_LARGE = "RESULT_TOO_LARGE"

# 可重试的错误码：限流退避、索引等待、上游有限次重试、沙箱有限次重试
RETRYABLE_CODES = frozenset({RATE_LIMITED, INDEX_NOT_READY, UPSTREAM_ERROR, SANDBOX_ERROR})


class ToolError(Exception):
    """工具调用失败；序列化后即为 docs/02 第 4.3 节的 error 结构。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = code in RETRYABLE_CODES if retryable is None else retryable
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }
