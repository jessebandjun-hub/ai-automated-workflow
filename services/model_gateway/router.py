"""模型目录与路由策略（docs/01 第 9 节）。

路由按「任务阶段 + 档位 + 隐私级别」选择模型：阶段决定默认档位，
Agent 配置的 model_tier 可覆盖；no_egress 项目强制只走本地模型。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from packages.common.errors import InvalidArgumentError
from services.model_gateway.errors import ModelUnavailableError

NO_EGRESS = "no_egress"
DEFAULT_TIER_NAME = "medium"


class ModelTier(StrEnum):
    LIGHT = "light"
    MEDIUM = "medium"
    HIGH = "high"
    REVIEW = "review"


@dataclass(frozen=True)
class ModelSpec:
    name: str
    provider: str
    tier: ModelTier
    local: bool = False
    enabled: bool = True
    price_prompt_per_1k: Decimal = Decimal("0")
    price_completion_per_1k: Decimal = Decimal("0")

    @property
    def model_id(self) -> str:
        return f"{self.provider}/{self.name}"


# 阶段 → 默认档位（docs/01 第 9 节路由表）
STAGE_TIERS: dict[str, ModelTier] = {
    "project_resolve": ModelTier.LIGHT,
    "intent_classify": ModelTier.LIGHT,
    "context_trim": ModelTier.LIGHT,
    "report": ModelTier.LIGHT,
    "card": ModelTier.LIGHT,
    "retrieval_summarize": ModelTier.MEDIUM,
    "evidence_summarize": ModelTier.MEDIUM,
    "analyze": ModelTier.HIGH,
    "analyzing": ModelTier.HIGH,
    "design": ModelTier.HIGH,
    "code_review": ModelTier.REVIEW,
}
DEFAULT_TIER = ModelTier(DEFAULT_TIER_NAME)


class _ModelFileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=32)
    tier: ModelTier
    local: bool = False
    enabled: bool = True
    price_prompt_per_1k: Decimal = Decimal("0")
    price_completion_per_1k: Decimal = Decimal("0")


class _CatalogFileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[_ModelFileModel] = Field(default_factory=list)


class ModelCatalog:
    """模型目录：按声明顺序保存，路由取档位内第一个可用模型。"""

    def __init__(self, models: Sequence[ModelSpec]) -> None:
        self._models = tuple(models)

    @property
    def models(self) -> tuple[ModelSpec, ...]:
        return self._models

    def candidates(
        self, tier: ModelTier, *, privacy_level: str = "standard"
    ) -> tuple[ModelSpec, ...]:
        return tuple(
            model
            for model in self._models
            if model.enabled and model.tier is tier and (privacy_level != NO_EGRESS or model.local)
        )


def load_model_catalog(path: Path) -> ModelCatalog:
    """加载模型目录；格式错误、重复模型或未知字段统一抛 InvalidArgumentError。"""
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise InvalidArgumentError("模型配置文件不存在", details={"file": str(path)}) from exc
    except yaml.YAMLError as exc:
        raise InvalidArgumentError(
            "模型配置不是合法的 YAML", details={"file": path.name, "reason": str(exc)}
        ) from exc
    if not isinstance(raw, dict):
        raise InvalidArgumentError("模型配置顶层必须是映射", details={"file": path.name})

    try:
        parsed = _CatalogFileModel.model_validate(raw)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "模型配置校验失败",
            details={"file": path.name, "errors": exc.errors(include_url=False)},
        ) from exc

    models = [
        ModelSpec(
            name=item.name,
            provider=item.provider,
            tier=item.tier,
            local=item.local,
            enabled=item.enabled,
            price_prompt_per_1k=item.price_prompt_per_1k,
            price_completion_per_1k=item.price_completion_per_1k,
        )
        for item in parsed.models
    ]
    seen: set[str] = set()
    for model in models:
        if model.model_id in seen:
            raise InvalidArgumentError("模型重复声明", details={"model": model.model_id})
        seen.add(model.model_id)
    return ModelCatalog(models)


@dataclass(frozen=True)
class RouteRequest:
    stage: str
    tier: ModelTier | None = None
    privacy_level: str = "standard"


def resolve_tier(request: RouteRequest) -> ModelTier:
    if request.tier is not None:
        return request.tier
    return STAGE_TIERS.get(request.stage, DEFAULT_TIER)


def select_models(
    catalog: ModelCatalog, request: RouteRequest, *, max_fallbacks: int = 1
) -> tuple[ModelSpec, ...]:
    """返回主模型与最多 max_fallbacks 个备用模型；无可用模型即抛 ModelUnavailableError。"""
    tier = resolve_tier(request)
    candidates = catalog.candidates(tier, privacy_level=request.privacy_level)
    if not candidates:
        raise ModelUnavailableError(
            "没有可用的模型",
            details={
                "tier": str(tier),
                "stage": request.stage,
                "privacy_level": request.privacy_level,
            },
        )
    return candidates[: max_fallbacks + 1]
