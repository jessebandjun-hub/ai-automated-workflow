"""LiteLLM 封装（docs/01 第 9 节，docs/04 model_gateway/providers.py）。

业务层不得直接调用 LiteLLM，统一经由 ModelGateway；本模块只负责单次调用与用量提取。
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from packages.common.errors import UpstreamError
from services.model_gateway.router import ModelSpec
from services.model_gateway.usage import TokenUsage

DEFAULT_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class ProviderResult:
    content: str
    usage: TokenUsage
    model_name: str
    provider: str
    duration_ms: int


class ModelProvider(Protocol):
    async def complete(
        self,
        *,
        model: ModelSpec,
        messages: Sequence[dict[str, str]],
        temperature: float,
        max_tokens: int | None,
    ) -> ProviderResult: ...


class LiteLLMProvider:
    """通过 LiteLLM 统一接入本地与云端模型。"""

    def __init__(
        self,
        *,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        api_base: str = "",
        api_key: str = "",
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._api_base = api_base
        self._api_key = api_key

    async def complete(
        self,
        *,
        model: ModelSpec,
        messages: Sequence[dict[str, str]],
        temperature: float,
        max_tokens: int | None,
    ) -> ProviderResult:
        litellm = importlib.import_module("litellm")
        started = time.perf_counter()
        kwargs: dict[str, Any] = {}
        if self._api_base:
            kwargs["api_base"] = self._api_base
        if self._api_key:
            kwargs["api_key"] = self._api_key
        try:
            response: Any = await litellm.acompletion(
                model=model.model_id,
                messages=list(messages),
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=self._timeout_seconds,
                **kwargs,
            )
        except Exception as exc:
            raise UpstreamError(
                "模型调用失败",
                details={"model": model.model_id, "error": type(exc).__name__},
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000)
        usage = getattr(response, "usage", None)
        return ProviderResult(
            content=str(response.choices[0].message.content or ""),
            usage=TokenUsage(
                prompt=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion=int(getattr(usage, "completion_tokens", 0) or 0),
            ),
            model_name=model.name,
            provider=model.provider,
            duration_ms=duration_ms,
        )
