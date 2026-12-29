"""模型网关：LiteLLM 接入、路由、预算、降级与用量（docs/05 P2-4）。"""

from services.model_gateway.budget import TaskBudget
from services.model_gateway.errors import (
    BUDGET_EXCEEDED,
    MODEL_UNAVAILABLE,
    BudgetExceededError,
    ModelUnavailableError,
)
from services.model_gateway.gateway import ModelGateway, ModelRequest, ModelResponse
from services.model_gateway.providers import LiteLLMProvider, ModelProvider, ProviderResult
from services.model_gateway.router import (
    DEFAULT_TIER,
    NO_EGRESS,
    STAGE_TIERS,
    ModelCatalog,
    ModelSpec,
    ModelTier,
    RouteRequest,
    load_model_catalog,
    resolve_tier,
    select_models,
)
from services.model_gateway.usage import TokenUsage, UsageRecord, aggregate_usage

__all__ = [
    "BUDGET_EXCEEDED",
    "DEFAULT_TIER",
    "MODEL_UNAVAILABLE",
    "NO_EGRESS",
    "STAGE_TIERS",
    "BudgetExceededError",
    "LiteLLMProvider",
    "ModelCatalog",
    "ModelGateway",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "ModelSpec",
    "ModelTier",
    "ModelUnavailableError",
    "ProviderResult",
    "RouteRequest",
    "TaskBudget",
    "TokenUsage",
    "UsageRecord",
    "aggregate_usage",
    "load_model_catalog",
    "resolve_tier",
    "select_models",
]
