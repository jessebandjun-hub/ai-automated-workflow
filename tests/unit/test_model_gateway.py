"""模型网关：目录、路由、预算、用量与降级（docs/01 第 9 节）。"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from packages.common.errors import InvalidArgumentError, UpstreamError
from services.model_gateway.budget import TaskBudget
from services.model_gateway.errors import BudgetExceededError, ModelUnavailableError
from services.model_gateway.gateway import ModelGateway, ModelRequest
from services.model_gateway.providers import LiteLLMProvider, ProviderResult
from services.model_gateway.router import (
    DEFAULT_TIER,
    ModelCatalog,
    ModelSpec,
    ModelTier,
    RouteRequest,
    load_model_catalog,
    resolve_tier,
    select_models,
)
from services.model_gateway.usage import TokenUsage, UsageRecord, aggregate_usage

CATALOG_YAML = """
models:
  - name: local-light
    provider: ollama
    tier: light
    local: true
    enabled: true
  - name: cloud-light
    provider: openai
    tier: light
    local: false
    enabled: true
    price_prompt_per_1k: "0.001"
    price_completion_per_1k: "0.002"
  - name: cloud-high
    provider: openai
    tier: high
    local: false
    enabled: true
    price_prompt_per_1k: "0.01"
    price_completion_per_1k: "0.02"
  - name: off-medium
    provider: openai
    tier: medium
    enabled: false
"""

MESSAGES = [{"role": "user", "content": "hi"}]


class FakeProvider:
    def __init__(self, outcomes: list[ProviderResult | Exception]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[ModelSpec] = []

    async def complete(
        self,
        *,
        model: ModelSpec,
        messages: Sequence[dict[str, str]],
        temperature: float,
        max_tokens: int | None,
    ) -> ProviderResult:
        self.calls.append(model)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_result(model: ModelSpec, *, prompt: int = 10, completion: int = 5) -> ProviderResult:
    return ProviderResult(
        content="{}",
        usage=TokenUsage(prompt=prompt, completion=completion),
        model_name=model.name,
        provider=model.provider,
        duration_ms=100,
    )


@pytest.fixture
def catalog(tmp_path: Path) -> ModelCatalog:
    path = tmp_path / "models.yaml"
    path.write_text(CATALOG_YAML, encoding="utf-8")
    return load_model_catalog(path)


def test_load_catalog_parses_models(catalog: ModelCatalog) -> None:
    assert [model.model_id for model in catalog.models] == [
        "ollama/local-light",
        "openai/cloud-light",
        "openai/cloud-high",
        "openai/off-medium",
    ]
    assert catalog.models[1].price_completion_per_1k == Decimal("0.002")


def test_load_catalog_rejects_invalid_files(tmp_path: Path) -> None:
    with pytest.raises(InvalidArgumentError):
        load_model_catalog(tmp_path / "missing.yaml")

    bad_tier = tmp_path / "bad-tier.yaml"
    bad_tier.write_text("models:\n  - {name: m, provider: p, tier: ultra}\n", encoding="utf-8")
    with pytest.raises(InvalidArgumentError):
        load_model_catalog(bad_tier)

    duplicate = tmp_path / "duplicate.yaml"
    duplicate.write_text(
        "models:\n"
        "  - {name: m, provider: p, tier: light}\n"
        "  - {name: m, provider: p, tier: high}\n",
        encoding="utf-8",
    )
    with pytest.raises(InvalidArgumentError):
        load_model_catalog(duplicate)

    extra = tmp_path / "extra.yaml"
    extra.write_text("models:\n  - {name: m, provider: p, tier: light, unknown: 1}\n", "utf-8")
    with pytest.raises(InvalidArgumentError):
        load_model_catalog(extra)


def test_resolve_tier_by_stage_and_override() -> None:
    assert resolve_tier(RouteRequest(stage="analyze")) is ModelTier.HIGH
    assert resolve_tier(RouteRequest(stage="analyzing")) is ModelTier.HIGH
    assert resolve_tier(RouteRequest(stage="project_resolve")) is ModelTier.LIGHT
    assert resolve_tier(RouteRequest(stage="code_review")) is ModelTier.REVIEW
    assert resolve_tier(RouteRequest(stage="unknown-stage")) is DEFAULT_TIER
    assert resolve_tier(RouteRequest(stage="analyze", tier=ModelTier.LIGHT)) is ModelTier.LIGHT


def test_select_models_returns_primary_and_one_fallback(catalog: ModelCatalog) -> None:
    models = select_models(catalog, RouteRequest(stage="project_resolve"))
    assert [model.name for model in models] == ["local-light", "cloud-light"]
    assert len(select_models(catalog, RouteRequest(stage="project_resolve"), max_fallbacks=0)) == 1


def test_no_egress_forces_local_models(catalog: ModelCatalog) -> None:
    models = select_models(
        catalog, RouteRequest(stage="project_resolve", privacy_level="no_egress")
    )
    assert [model.name for model in models] == ["local-light"]
    with pytest.raises(ModelUnavailableError):
        select_models(catalog, RouteRequest(stage="analyze", privacy_level="no_egress"))


def test_disabled_models_are_not_selectable(catalog: ModelCatalog) -> None:
    with pytest.raises(ModelUnavailableError):
        select_models(catalog, RouteRequest(stage="retrieval_summarize"))


def test_usage_cost_and_aggregation(catalog: ModelCatalog) -> None:
    model = catalog.models[2]  # cloud-high：0.01 / 0.02 每千 token
    first = UsageRecord(model=model, usage=TokenUsage(prompt=1000, completion=500), duration_ms=100)
    second = UsageRecord(
        model=model, usage=TokenUsage(prompt=100, completion=100), duration_ms=50, fallback=True
    )
    assert first.cost == Decimal("0.020000")
    assert second.cost == Decimal("0.003000")

    usage = aggregate_usage([first, second])
    assert usage == {
        "prompt": 1100,
        "completion": 600,
        "total": 1700,
        "cost": 0.023,
        "duration_ms": 150,
        "calls": 2,
    }
    assert aggregate_usage([])["calls"] == 0


def test_task_budget_boundaries() -> None:
    TaskBudget(token_budget=100, token_used=60).ensure_available(requested_tokens=40)
    TaskBudget(token_budget=None, token_used=10**9).ensure_available(requested_tokens=10**9)
    TaskBudget(token_budget=100, token_used=60).ensure_available(requested_tokens=-5)
    with pytest.raises(BudgetExceededError):
        TaskBudget(token_budget=100, token_used=60).ensure_available(requested_tokens=41)


async def test_budget_blocks_exhausted_and_prompt_only(catalog: ModelCatalog) -> None:
    provider = FakeProvider([])
    gateway = ModelGateway(catalog=catalog, provider=provider)
    for used in (100, 99):
        with pytest.raises(BudgetExceededError):
            await gateway.complete(
                ModelRequest(messages=MESSAGES, stage="analyze", budget=TaskBudget(100, used))
            )
    assert not provider.calls


async def test_gateway_records_usage(catalog: ModelCatalog) -> None:
    model = catalog.models[2]
    provider = FakeProvider([make_result(model, prompt=1000, completion=500)])
    gateway = ModelGateway(catalog=catalog, provider=provider)

    response = await gateway.complete(
        ModelRequest(messages=MESSAGES, stage="analyze", max_tokens=100)
    )
    assert response.model is model
    assert response.usage.total == 1500
    assert response.records[0].fallback is False
    assert provider.calls == [model]


async def test_gateway_falls_back_once(catalog: ModelCatalog) -> None:
    primary, fallback = catalog.models[0], catalog.models[1]
    provider = FakeProvider([UpstreamError("上游失败"), make_result(fallback)])
    gateway = ModelGateway(catalog=catalog, provider=provider)

    response = await gateway.complete(ModelRequest(messages=MESSAGES, stage="project_resolve"))
    assert response.model is fallback
    assert response.records[0].fallback is True
    assert provider.calls == [primary, fallback]


async def test_gateway_raises_when_all_models_fail(catalog: ModelCatalog) -> None:
    provider = FakeProvider([UpstreamError("失败"), TimeoutError()])
    gateway = ModelGateway(catalog=catalog, provider=provider)

    with pytest.raises(ModelUnavailableError) as exc:
        await gateway.complete(ModelRequest(messages=MESSAGES, stage="project_resolve"))
    assert len(exc.value.details["failures"]) == 2


async def test_budget_blocks_before_calling_provider(catalog: ModelCatalog) -> None:
    provider = FakeProvider([make_result(catalog.models[0])])
    gateway = ModelGateway(catalog=catalog, provider=provider)

    with pytest.raises(BudgetExceededError):
        await gateway.complete(
            ModelRequest(
                messages=MESSAGES,
                stage="project_resolve",
                max_tokens=500,
                budget=TaskBudget(token_budget=100, token_used=0),
            )
        )
    assert provider.calls == []


async def test_non_retryable_error_is_not_downgraded(catalog: ModelCatalog) -> None:
    provider = FakeProvider([InvalidArgumentError("参数错误")])
    gateway = ModelGateway(catalog=catalog, provider=provider)

    with pytest.raises(InvalidArgumentError):
        await gateway.complete(ModelRequest(messages=MESSAGES, stage="project_resolve"))
    assert len(provider.calls) == 1


async def test_litellm_provider_forwards_endpoint_config(
    catalog: ModelCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    captured: dict[str, object] = {}

    async def fake_acompletion(**kwargs: object) -> object:
        captured.update(kwargs)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content='{"ok": true}'))],
            usage=types.SimpleNamespace(prompt_tokens=12, completion_tokens=4),
        )

    monkeypatch.setitem(sys.modules, "litellm", types.SimpleNamespace(acompletion=fake_acompletion))
    provider = LiteLLMProvider(
        timeout_seconds=30,
        api_base="http://127.0.0.1:8081/v1",
        api_key="test-key",
    )
    result = await provider.complete(
        model=catalog.models[2],
        messages=MESSAGES,
        temperature=0.2,
        max_tokens=100,
    )

    assert captured["model"] == "openai/cloud-high"
    assert captured["api_base"] == "http://127.0.0.1:8081/v1"
    assert captured["api_key"] == "test-key"
    assert captured["timeout"] == 30
    assert result.content == '{"ok": true}'
    assert result.usage.prompt == 12
    assert result.usage.completion == 4
