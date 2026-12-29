"""模型目录响应模型（docs/03 第 3.6 节）。"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel


class ModelResponse(BaseModel):
    model_id: str
    name: str
    provider: str
    tier: str
    local: bool
    enabled: bool
    price_prompt_per_1k: Decimal
    price_completion_per_1k: Decimal
