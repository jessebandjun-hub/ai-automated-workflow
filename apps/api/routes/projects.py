"""项目管理接口骨架。业务实现见 docs/05 开发计划 P1。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("", summary="注册项目")
async def create_project() -> None:
    raise NotImplementedYetError("项目注册（P1-2）")


@router.get("", summary="项目列表")
async def list_projects() -> None:
    raise NotImplementedYetError("项目列表（P1-2）")


@router.get("/{project_id}", summary="项目详情")
async def get_project(project_id: str) -> None:
    raise NotImplementedYetError("项目详情（P1-2）")


@router.put("/{project_id}", summary="更新项目配置")
async def update_project(project_id: str) -> None:
    raise NotImplementedYetError("项目配置更新（P1-2）")


@router.post("/{project_id}/review", summary="审核项目配置")
async def review_project(project_id: str) -> None:
    raise NotImplementedYetError("项目配置审核（P1-2）")


@router.post("/{project_id}/sync", summary="触发 Git 同步与索引更新")
async def sync_project(project_id: str) -> None:
    raise NotImplementedYetError("Git 同步与索引（P1-3、P1-9）")


@router.get("/{project_id}/context", summary="查看上下文与索引状态")
async def get_project_context(project_id: str) -> None:
    raise NotImplementedYetError("上下文状态（P1-9）")


@router.post("/{project_id}/context/reindex", summary="触发全量重建索引")
async def reindex_project(project_id: str) -> None:
    raise NotImplementedYetError("全量重建索引（P1-9）")


@router.get("/{project_id}/members", summary="项目成员列表")
async def list_members(project_id: str) -> None:
    raise NotImplementedYetError("项目成员（P1-2）")


@router.post("/{project_id}/members", summary="添加项目成员")
async def add_member(project_id: str) -> None:
    raise NotImplementedYetError("项目成员（P1-2）")
