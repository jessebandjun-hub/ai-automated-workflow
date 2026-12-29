"""审批管理接口骨架。业务实现见 docs/05 开发计划 P3。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("", summary="创建审批单")
async def create_approval() -> None:
    raise NotImplementedYetError("审批单创建（P3-3）")


@router.get("", summary="审批列表")
async def list_approvals() -> None:
    raise NotImplementedYetError("审批列表（P3-3）")


@router.get("/pending", summary="我的待审批")
async def list_pending_approvals() -> None:
    raise NotImplementedYetError("待审批列表（P3-7）")


@router.get("/{approval_id}", summary="审批详情")
async def get_approval(approval_id: str) -> None:
    raise NotImplementedYetError("审批详情（P3-3）")


@router.post("/{approval_id}/approve", summary="审批通过")
async def approve(approval_id: str) -> None:
    raise NotImplementedYetError("审批通过（P3-3）")


@router.post("/{approval_id}/reject", summary="审批驳回")
async def reject(approval_id: str) -> None:
    raise NotImplementedYetError("审批驳回（P3-3）")


@router.post("/{approval_id}/feedback", summary="补充意见")
async def feedback(approval_id: str) -> None:
    raise NotImplementedYetError("审批意见（P3-3）")
