"""审计与可观测接口骨架。业务实现见 docs/05 开发计划 P3-9、P7。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.get("/audit-logs", summary="审计查询")
async def list_audit_logs() -> None:
    raise NotImplementedYetError("审计查询（P3-9）")


@router.get("/metrics/tasks", summary="任务指标")
async def task_metrics() -> None:
    raise NotImplementedYetError("任务指标（P7-3）")


@router.get("/metrics/costs", summary="成本指标")
async def cost_metrics() -> None:
    raise NotImplementedYetError("成本指标（P7-2）")


@router.get("/metrics/quality", summary="质量指标")
async def quality_metrics() -> None:
    raise NotImplementedYetError("质量指标（P7-3）")
