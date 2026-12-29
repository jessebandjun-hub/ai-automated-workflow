"""任务管理接口骨架。业务实现见 docs/05 开发计划 P2。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("", summary="创建任务")
async def create_task() -> None:
    raise NotImplementedYetError("任务创建（P2-1）")


@router.get("", summary="任务列表")
async def list_tasks() -> None:
    raise NotImplementedYetError("任务列表（P2-10）")


@router.get("/{task_id}", summary="任务详情")
async def get_task(task_id: str) -> None:
    raise NotImplementedYetError("任务详情（P2-10）")


@router.post("/{task_id}/start", summary="启动任务")
async def start_task(task_id: str) -> None:
    raise NotImplementedYetError("任务启动（P2-1）")


@router.post("/{task_id}/cancel", summary="取消任务")
async def cancel_task(task_id: str) -> None:
    raise NotImplementedYetError("任务取消（P2-1）")


@router.post("/{task_id}/resume", summary="补充信息后恢复任务")
async def resume_task(task_id: str) -> None:
    raise NotImplementedYetError("任务恢复（P2-1）")


@router.get("/{task_id}/events", summary="任务事件")
async def list_task_events(task_id: str) -> None:
    raise NotImplementedYetError("任务事件流（P2-10）")


@router.get("/{task_id}/runs", summary="Agent 执行记录列表")
async def list_task_runs(task_id: str) -> None:
    raise NotImplementedYetError("Agent 执行记录（P2-10）")


@router.get("/{task_id}/runs/{run_id}", summary="Agent 执行记录详情")
async def get_task_run(task_id: str, run_id: str) -> None:
    raise NotImplementedYetError("Agent 执行记录详情（P2-10）")


@router.get("/{task_id}/context", summary="任务上下文快照")
async def get_task_context(task_id: str) -> None:
    raise NotImplementedYetError("任务上下文（P1-10）")


@router.get("/{task_id}/report", summary="研发分析报告")
async def get_task_report(task_id: str) -> None:
    raise NotImplementedYetError("分析报告（P2-11）")
