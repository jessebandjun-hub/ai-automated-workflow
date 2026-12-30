"""编排器错误。"""

from __future__ import annotations

from typing import Any

from packages.common.errors import AppError


class LoopStepError(AppError):
    """闭环中的某一步失败（工具调用、模型调用或证据校验）。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("LOOP_STEP_FAILED", message, 500, details=details)
