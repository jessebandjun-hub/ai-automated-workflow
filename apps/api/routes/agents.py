"""Agent 配置接口骨架。业务实现见 docs/05 开发计划 P7。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.get("", summary="Agent 配置列表")
async def list_agents() -> None:
    raise NotImplementedYetError("Agent 配置（P7-5）")


@router.get("/{agent_type}", summary="Agent 配置详情")
async def get_agent(agent_type: str) -> None:
    raise NotImplementedYetError("Agent 配置详情（P7-5）")


@router.put("/{agent_type}/config", summary="更新 Agent 配置")
async def update_agent_config(agent_type: str) -> None:
    raise NotImplementedYetError("Agent 配置更新（P7-5）")


@router.get("/{agent_type}/prompts", summary="Prompt 版本列表")
async def list_prompts(agent_type: str) -> None:
    raise NotImplementedYetError("Prompt 版本（P7-5）")


@router.post("/{agent_type}/prompts", summary="提交新 Prompt 版本")
async def create_prompt(agent_type: str) -> None:
    raise NotImplementedYetError("Prompt 提交（P7-5）")
