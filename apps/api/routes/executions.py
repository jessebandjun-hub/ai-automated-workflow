"""Git 与执行接口骨架。业务实现见 docs/05 开发计划 P4–P6。

挂载前缀为 /api/v1/tasks，路径与 docs/03 第 3.5 节一致。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user
from packages.common.errors import NotImplementedYetError

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("/{task_id}/worktree", summary="创建任务工作区")
async def create_worktree(task_id: str) -> None:
    raise NotImplementedYetError("Worktree 创建（P4-2）")


@router.get("/{task_id}/diff", summary="获取 Diff")
async def get_diff(task_id: str) -> None:
    raise NotImplementedYetError("Diff 查询（P4-7）")


@router.post("/{task_id}/test", summary="执行测试")
async def run_test(task_id: str) -> None:
    raise NotImplementedYetError("测试执行（P4-3）")


@router.post("/{task_id}/build", summary="执行构建")
async def run_build(task_id: str) -> None:
    raise NotImplementedYetError("构建执行（P4-3）")


@router.post("/{task_id}/merge-request", summary="创建合并请求")
async def create_merge_request(task_id: str) -> None:
    raise NotImplementedYetError("MR 创建（P5-3）")


@router.post("/{task_id}/deploy", summary="请求部署")
async def request_deploy(task_id: str) -> None:
    raise NotImplementedYetError("部署请求（P6-3）")


@router.post("/{task_id}/rollback", summary="回滚部署")
async def rollback_deploy(task_id: str) -> None:
    raise NotImplementedYetError("部署回滚（P6-4）")


@router.get("/{task_id}/test-results", summary="测试报告列表")
async def list_test_results(task_id: str) -> None:
    raise NotImplementedYetError("测试报告（P4-7）")


@router.get("/{task_id}/deployments", summary="部署记录")
async def list_deployments(task_id: str) -> None:
    raise NotImplementedYetError("部署记录（P6-6）")
