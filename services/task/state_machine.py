"""任务状态机（docs/01 第 5.2 节）。纯函数，不依赖数据库，便于单测。

状态图给出系统/Agent 驱动的转移；人工取消的可用状态取自同节「状态说明」表。
终态不可再转移；失败重试以任务版本 +1 重新进入流程，不属于状态转移。
"""

from __future__ import annotations

from enum import StrEnum

from packages.common.errors import InvalidArgumentError, StateConflictError


class TaskStatus(StrEnum):
    CREATED = "created"
    CONTEXT_LOADING = "context_loading"
    ANALYZING = "analyzing"
    DESIGNING = "designing"
    PENDING_SOLUTION_APPROVAL = "pending_solution_approval"
    APPROVED = "approved"
    DEVELOPING = "developing"
    TESTING = "testing"
    PENDING_CODE_APPROVAL = "pending_code_approval"
    ESCALATED = "escalated"
    CODE_APPROVED = "code_approved"
    MERGING = "merging"
    PENDING_DEPLOY_APPROVAL = "pending_deploy_approval"
    DEPLOYING = "deploying"
    ROLLING_BACK = "rolling_back"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


class TaskAction(StrEnum):
    START = "start"
    CANCEL = "cancel"
    RESUME = "resume"


TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({TaskStatus.CONTEXT_LOADING}),
    TaskStatus.CONTEXT_LOADING: frozenset(
        {TaskStatus.ANALYZING, TaskStatus.FAILED, TaskStatus.BLOCKED}
    ),
    TaskStatus.ANALYZING: frozenset({TaskStatus.DESIGNING, TaskStatus.FAILED, TaskStatus.BLOCKED}),
    TaskStatus.DESIGNING: frozenset(
        {TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.FAILED, TaskStatus.BLOCKED}
    ),
    TaskStatus.PENDING_SOLUTION_APPROVAL: frozenset(
        {TaskStatus.DESIGNING, TaskStatus.APPROVED, TaskStatus.BLOCKED}
    ),
    TaskStatus.APPROVED: frozenset({TaskStatus.DEVELOPING}),
    TaskStatus.DEVELOPING: frozenset({TaskStatus.TESTING, TaskStatus.BLOCKED, TaskStatus.FAILED}),
    TaskStatus.TESTING: frozenset(
        {TaskStatus.PENDING_CODE_APPROVAL, TaskStatus.DEVELOPING, TaskStatus.FAILED}
    ),
    TaskStatus.PENDING_CODE_APPROVAL: frozenset(
        {TaskStatus.DEVELOPING, TaskStatus.ESCALATED, TaskStatus.CODE_APPROVED}
    ),
    TaskStatus.ESCALATED: frozenset({TaskStatus.PENDING_CODE_APPROVAL}),
    TaskStatus.CODE_APPROVED: frozenset({TaskStatus.MERGING}),
    TaskStatus.MERGING: frozenset({TaskStatus.PENDING_DEPLOY_APPROVAL, TaskStatus.FAILED}),
    TaskStatus.PENDING_DEPLOY_APPROVAL: frozenset({TaskStatus.DEPLOYING, TaskStatus.COMPLETED}),
    TaskStatus.DEPLOYING: frozenset({TaskStatus.COMPLETED, TaskStatus.ROLLING_BACK}),
    TaskStatus.ROLLING_BACK: frozenset({TaskStatus.FAILED}),
    TaskStatus.BLOCKED: frozenset({TaskStatus.ANALYZING}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}

TERMINAL_STATUSES = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED})

# 允许人工取消的状态（状态说明表），与状态图中的取消边取并集
CANCELLABLE_STATUSES = frozenset(
    {
        TaskStatus.CREATED,
        TaskStatus.CONTEXT_LOADING,
        TaskStatus.ANALYZING,
        TaskStatus.DESIGNING,
        TaskStatus.PENDING_SOLUTION_APPROVAL,
        TaskStatus.APPROVED,
        TaskStatus.DEVELOPING,
        TaskStatus.TESTING,
        TaskStatus.PENDING_DEPLOY_APPROVAL,
        TaskStatus.ESCALATED,
        TaskStatus.BLOCKED,
    }
)

APPROVAL_GATES = frozenset(
    {
        TaskStatus.PENDING_SOLUTION_APPROVAL,
        TaskStatus.PENDING_CODE_APPROVAL,
        TaskStatus.PENDING_DEPLOY_APPROVAL,
    }
)


def parse_status(value: str) -> TaskStatus:
    try:
        return TaskStatus(value)
    except ValueError as exc:
        raise InvalidArgumentError("未知的任务状态", details={"status": value}) from exc


def is_terminal(status: TaskStatus) -> bool:
    return status in TERMINAL_STATUSES


def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    if current in TERMINAL_STATUSES:
        return False
    if target is TaskStatus.CANCELLED:
        return current in CANCELLABLE_STATUSES
    return target in TRANSITIONS[current]


def requires_approval_record(current: TaskStatus, target: TaskStatus) -> bool:
    """进入闸门必须已有审批单；离开闸门必须有关联审批记录（人工取消除外）。"""
    if target in APPROVAL_GATES:
        return True
    return current in APPROVAL_GATES and target is not TaskStatus.CANCELLED


def ensure_transition(
    current: TaskStatus, target: TaskStatus, *, approval_id: str | None = None
) -> None:
    """校验一次状态转移；不满足即抛 StateConflictError。"""
    if not can_transition(current, target):
        raise StateConflictError(
            "不允许的任务状态转移",
            details={"from": str(current), "to": str(target)},
        )
    if requires_approval_record(current, target) and not approval_id:
        raise StateConflictError(
            "缺少关联审批记录",
            details={"from": str(current), "to": str(target)},
        )


def target_for_action(action: TaskAction, current: TaskStatus) -> TaskStatus:
    """人工动作对应的目标状态；当前状态不允许该动作即抛 StateConflictError。"""
    if action is TaskAction.START:
        if current is not TaskStatus.CREATED:
            raise StateConflictError(
                "只有 created 状态的任务可以启动", details={"status": str(current)}
            )
        return TaskStatus.CONTEXT_LOADING
    if action is TaskAction.CANCEL:
        if current not in CANCELLABLE_STATUSES:
            raise StateConflictError("当前状态不允许取消", details={"status": str(current)})
        return TaskStatus.CANCELLED
    if current is not TaskStatus.BLOCKED:
        raise StateConflictError(
            "只有 blocked 状态的任务可以恢复", details={"status": str(current)}
        )
    return TaskStatus.ANALYZING
