"""模型与路由配置接口骨架。业务实现见 docs/05 开发计划 P2-4。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.get("", summary="模型列表与状态")
async def list_models() -> None:
    raise NotImplementedYetError("模型列表（P2-4）")


@router.put("/routing", summary="更新路由策略")
async def update_routing() -> None:
    raise NotImplementedYetError("模型路由配置（P2-4）")


@router.get("/usage", summary="用量与成本")
async def get_usage() -> None:
    raise NotImplementedYetError("成本统计（P7-2）")


@router.put("/projects/{project_id}/budget", summary="项目预算设置")
async def set_project_budget(project_id: str) -> None:
    raise NotImplementedYetError("预算设置（P7-2）")
