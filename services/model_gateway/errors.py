"""模型网关错误（docs/01 第 9 节）。"""

from __future__ import annotations

from typing import Any

from packages.common.errors import AppError

BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"


class BudgetExceededError(AppError):
    """预算熔断：后续模型调用被阻断，任务转 blocked 等待管理员调整。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(BUDGET_EXCEEDED, message, 409, details=details)


class ModelUnavailableError(AppError):
    """主模型与备用模型均不可用，任务失败并保留已产出中间结果。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(MODEL_UNAVAILABLE, message, 503, details=details)
