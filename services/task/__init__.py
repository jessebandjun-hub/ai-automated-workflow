"""任务服务：状态机、任务与事件（docs/05 P2-1）。"""

from services.task.service import (
    AgentRunInfo,
    TaskEventInfo,
    TaskInfo,
    TaskService,
)
from services.task.state_machine import (
    APPROVAL_GATES,
    CANCELLABLE_STATUSES,
    TERMINAL_STATUSES,
    TRANSITIONS,
    TaskAction,
    TaskStatus,
    can_transition,
    ensure_transition,
    is_terminal,
    parse_status,
    requires_approval_record,
    target_for_action,
)

__all__ = [
    "APPROVAL_GATES",
    "CANCELLABLE_STATUSES",
    "TERMINAL_STATUSES",
    "TRANSITIONS",
    "AgentRunInfo",
    "TaskAction",
    "TaskEventInfo",
    "TaskInfo",
    "TaskService",
    "TaskStatus",
    "can_transition",
    "ensure_transition",
    "is_terminal",
    "parse_status",
    "requires_approval_record",
    "target_for_action",
]
