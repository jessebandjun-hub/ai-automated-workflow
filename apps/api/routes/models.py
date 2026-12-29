"""模型目录与路由配置接口（docs/03 第 3.6 节）。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends

from apps.api.dependencies import SettingsDep, get_current_user
from packages.common.errors import NotImplementedYetError
from packages.schemas import ModelResponse
from services.model_gateway.router import load_model_catalog

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.get("", response_model=list[ModelResponse], summary="模型列表与状态")
async def list_models(settings: SettingsDep) -> list[ModelResponse]:
    """模型目录：档位、单价、是否本地与是否启用。"""
    catalog = load_model_catalog(Path(settings.model_config_file))
    return [
        ModelResponse(
            model_id=model.model_id,
            name=model.name,
            provider=model.provider,
            tier=str(model.tier),
            local=model.local,
            enabled=model.enabled,
            price_prompt_per_1k=model.price_prompt_per_1k,
            price_completion_per_1k=model.price_completion_per_1k,
        )
        for model in catalog.models
    ]


@router.put("/routing", summary="更新路由策略")
async def update_routing() -> None:
    raise NotImplementedYetError("模型路由配置（P7-5）")


@router.get("/usage", summary="用量与成本")
async def get_usage() -> None:
    raise NotImplementedYetError("成本统计（P7-2）")


@router.put("/projects/{project_id}/budget", summary="项目预算设置")
async def set_project_budget(project_id: str) -> None:
    raise NotImplementedYetError("预算设置（P7-2）")
