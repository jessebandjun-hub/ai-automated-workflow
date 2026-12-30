"""模型网关：路由 → 预算 → 调用 → 降级 → 用量记录（docs/01 第 9 节）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from packages.common.errors import UpstreamError
from services.model_gateway.budget import TaskBudget
from services.model_gateway.errors import ModelUnavailableError
from services.model_gateway.providers import ModelProvider, ProviderResult
from services.model_gateway.router import (
    ModelCatalog,
    ModelSpec,
    ModelTier,
    RouteRequest,
    select_models,
)
from services.model_gateway.usage import TokenUsage, UsageRecord

DEFAULT_MAX_FALLBACKS = 1


@dataclass(frozen=True)
class ModelRequest:
    messages: Sequence[dict[str, str]]
    stage: str
    tier: ModelTier | None = None
    privacy_level: str = "standard"
    temperature: float = 0.2
    max_tokens: int | None = None
    budget: TaskBudget | None = None


@dataclass(frozen=True)
class ModelResponse:
    content: str
    model: ModelSpec
    usage: TokenUsage
    records: tuple[UsageRecord, ...]


class ModelGateway:
    """模型调用的唯一入口；主模型失败时最多降级一次。"""

    def __init__(
        self,
        *,
        catalog: ModelCatalog,
        provider: ModelProvider,
        max_fallbacks: int = DEFAULT_MAX_FALLBACKS,
    ) -> None:
        self._catalog = catalog
        self._provider = provider
        self._max_fallbacks = max_fallbacks

    async def complete(self, request: ModelRequest) -> ModelResponse:
        models = select_models(
            self._catalog,
            RouteRequest(
                stage=request.stage,
                tier=request.tier,
                privacy_level=request.privacy_level,
            ),
            max_fallbacks=self._max_fallbacks,
        )
        budget = request.budget
        if budget is not None and budget.token_budget is not None:
            # 保守预留输入及消息封装费用，实际用量以提供方返回为准。
            prompt = 3 + sum(8 + len(m["content"].encode("utf-8")) for m in request.messages)
            budget.ensure_available(requested_tokens=prompt + (request.max_tokens or 1))
            if request.max_tokens is None:
                remaining = budget.token_budget - budget.token_used - prompt
                request = replace(request, max_tokens=min(8192, remaining))

        failures: list[dict[str, str]] = []
        for index, model in enumerate(models):
            try:
                result = await self._call(model, request)
            except (UpstreamError, TimeoutError) as exc:
                failures.append({"model": model.model_id, "error": type(exc).__name__})
                continue
            record = UsageRecord(
                model=model,
                usage=result.usage,
                duration_ms=result.duration_ms,
                fallback=index > 0,
            )
            return ModelResponse(
                content=result.content,
                model=model,
                usage=result.usage,
                records=(record,),
            )

        raise ModelUnavailableError(
            "模型不可用",
            details={
                "models": [model.model_id for model in models],
                "failures": failures,
            },
        )

    async def _call(self, model: ModelSpec, request: ModelRequest) -> ProviderResult:
        return await self._provider.complete(
            model=model,
            messages=request.messages,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
