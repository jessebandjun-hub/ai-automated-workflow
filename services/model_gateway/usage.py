"""token 与成本统计（docs/01 第 9 节）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from services.model_gateway.router import ModelSpec

COST_QUANT = Decimal("0.000001")
TOKENS_PER_UNIT = Decimal(1000)


@dataclass(frozen=True)
class TokenUsage:
    prompt: int = 0
    completion: int = 0

    @property
    def total(self) -> int:
        return self.prompt + self.completion

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            prompt=self.prompt + other.prompt, completion=self.completion + other.completion
        )


@dataclass(frozen=True)
class UsageRecord:
    """单次模型调用记录：模型、token、耗时与是否走了降级。"""

    model: ModelSpec
    usage: TokenUsage
    duration_ms: int
    fallback: bool = False

    @property
    def cost(self) -> Decimal:
        prompt = Decimal(self.usage.prompt) / TOKENS_PER_UNIT * self.model.price_prompt_per_1k
        completion = (
            Decimal(self.usage.completion) / TOKENS_PER_UNIT * self.model.price_completion_per_1k
        )
        return (prompt + completion).quantize(COST_QUANT)


def aggregate_usage(records: Sequence[UsageRecord]) -> dict[str, Any]:
    """汇总为 agent_runs.token_usage：{prompt, completion, total, cost, duration_ms, calls}。"""
    usage = TokenUsage()
    cost = Decimal("0")
    duration_ms = 0
    for record in records:
        usage = usage + record.usage
        cost += record.cost
        duration_ms += record.duration_ms
    return {
        "prompt": usage.prompt,
        "completion": usage.completion,
        "total": usage.total,
        "cost": float(cost.quantize(COST_QUANT)),
        "duration_ms": duration_ms,
        "calls": len(records),
    }
