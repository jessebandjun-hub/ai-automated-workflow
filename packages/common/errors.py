"""统一业务异常。所有可预期错误都应转换为 AppError。"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """业务异常基类，序列化后即为 API 统一错误体。"""

    def __init__(
        self,
        code: str,
        message: str,
        http_status: int = 400,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable
        self.details = details or {}

    def to_payload(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "request_id": request_id,
                "retryable": self.retryable,
            }
        }


class InvalidArgumentError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("INVALID_ARGUMENT", message, 400, details=details)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "未认证或凭证已失效") -> None:
        super().__init__("UNAUTHORIZED", message, 401)


class PermissionDeniedError(AppError):
    def __init__(self, message: str = "权限不足", details: dict[str, Any] | None = None) -> None:
        super().__init__("PERMISSION_DENIED", message, 403, details=details)


class NotFoundError(AppError):
    def __init__(self, message: str = "资源不存在", details: dict[str, Any] | None = None) -> None:
        super().__init__("NOT_FOUND", message, 404, details=details)


class StateConflictError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("STATE_CONFLICT", message, 409, details=details)


class DuplicateRequestError(AppError):
    def __init__(self, message: str = "重复请求", details: dict[str, Any] | None = None) -> None:
        super().__init__("DUPLICATE_REQUEST", message, 409, details=details)


class UnprocessableError(AppError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(code, message, 422, details=details)


class RateLimitedError(AppError):
    def __init__(self, message: str = "请求过于频繁") -> None:
        super().__init__("RATE_LIMITED", message, 429, retryable=True)


class UpstreamError(AppError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("UPSTREAM_ERROR", message, 502, retryable=True, details=details)


class NotImplementedYetError(AppError):
    """路由已在骨架中注册，但业务实现属于后续阶段。"""

    def __init__(self, feature: str) -> None:
        super().__init__(
            "NOT_IMPLEMENTED",
            f"{feature} 尚未实现，属于后续开发阶段",
            501,
            details={"feature": feature},
        )
