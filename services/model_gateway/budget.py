"""任务级 token 预算与熔断（docs/01 第 9 节）。

项目日/月预算尚未纳入 project.yaml 配置（LimitsSection 不接受额外字段），
预算设置接口属 P7-2；本模块只实现任务级上限，超限即熔断。
"""

from __future__ import annotations

from dataclasses import dataclass

from services.model_gateway.errors import BudgetExceededError


@dataclass(frozen=True)
class TaskBudget:
    """任务 token 上限与已用量；上限为空表示不限制。"""

    token_budget: int | None
    token_used: int = 0

    def ensure_available(self, *, requested_tokens: int = 0) -> None:
        if self.token_budget is None:
            return
        projected = self.token_used + max(requested_tokens, 0)
        if self.token_used >= self.token_budget or projected > self.token_budget:
            raise BudgetExceededError(
                "任务 token 预算已用尽",
                details={
                    "token_budget": self.token_budget,
                    "token_used": self.token_used,
                    "requested_tokens": requested_tokens,
                },
            )
