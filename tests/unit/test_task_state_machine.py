"""任务状态机（docs/01 第 5.2 节）。"""

from __future__ import annotations

import pytest

from packages.common.errors import InvalidArgumentError, StateConflictError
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


def test_every_status_has_transition_entry() -> None:
    assert set(TRANSITIONS) == set(TaskStatus)


def test_terminal_statuses_have_no_outgoing_transitions() -> None:
    for status in TERMINAL_STATUSES:
        assert TRANSITIONS[status] == frozenset()
        assert is_terminal(status)
        assert not can_transition(status, TaskStatus.ANALYZING)
        assert not can_transition(status, TaskStatus.CANCELLED)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TaskStatus.CREATED, TaskStatus.CONTEXT_LOADING),
        (TaskStatus.CONTEXT_LOADING, TaskStatus.ANALYZING),
        (TaskStatus.CONTEXT_LOADING, TaskStatus.BLOCKED),
        (TaskStatus.ANALYZING, TaskStatus.DESIGNING),
        (TaskStatus.ANALYZING, TaskStatus.FAILED),
        (TaskStatus.DESIGNING, TaskStatus.PENDING_SOLUTION_APPROVAL),
        (TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.DESIGNING),
        (TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.APPROVED),
        (TaskStatus.APPROVED, TaskStatus.DEVELOPING),
        (TaskStatus.DEVELOPING, TaskStatus.TESTING),
        (TaskStatus.DEVELOPING, TaskStatus.BLOCKED),
        (TaskStatus.TESTING, TaskStatus.PENDING_CODE_APPROVAL),
        (TaskStatus.TESTING, TaskStatus.DEVELOPING),
        (TaskStatus.PENDING_CODE_APPROVAL, TaskStatus.ESCALATED),
        (TaskStatus.PENDING_CODE_APPROVAL, TaskStatus.CODE_APPROVED),
        (TaskStatus.ESCALATED, TaskStatus.PENDING_CODE_APPROVAL),
        (TaskStatus.CODE_APPROVED, TaskStatus.MERGING),
        (TaskStatus.MERGING, TaskStatus.PENDING_DEPLOY_APPROVAL),
        (TaskStatus.PENDING_DEPLOY_APPROVAL, TaskStatus.DEPLOYING),
        (TaskStatus.PENDING_DEPLOY_APPROVAL, TaskStatus.COMPLETED),
        (TaskStatus.DEPLOYING, TaskStatus.COMPLETED),
        (TaskStatus.DEPLOYING, TaskStatus.ROLLING_BACK),
        (TaskStatus.ROLLING_BACK, TaskStatus.FAILED),
        (TaskStatus.BLOCKED, TaskStatus.ANALYZING),
    ],
)
def test_state_diagram_edges_are_allowed(current: TaskStatus, target: TaskStatus) -> None:
    assert can_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TaskStatus.CREATED, TaskStatus.ANALYZING),
        (TaskStatus.CREATED, TaskStatus.COMPLETED),
        (TaskStatus.ANALYZING, TaskStatus.APPROVED),
        (TaskStatus.DESIGNING, TaskStatus.ANALYZING),
        (TaskStatus.APPROVED, TaskStatus.TESTING),
        (TaskStatus.BLOCKED, TaskStatus.DESIGNING),
        (TaskStatus.PENDING_CODE_APPROVAL, TaskStatus.COMPLETED),
        (TaskStatus.MERGING, TaskStatus.DEPLOYING),
    ],
)
def test_illegal_transitions_are_rejected(current: TaskStatus, target: TaskStatus) -> None:
    assert not can_transition(current, target)
    with pytest.raises(StateConflictError):
        ensure_transition(current, target)


def test_cancel_follows_status_table() -> None:
    for status in CANCELLABLE_STATUSES:
        assert can_transition(status, TaskStatus.CANCELLED)
    for status in set(TaskStatus) - CANCELLABLE_STATUSES:
        assert not can_transition(status, TaskStatus.CANCELLED)


def test_entering_gate_requires_approval_record() -> None:
    for gate in APPROVAL_GATES:
        assert requires_approval_record(TaskStatus.DESIGNING, gate)
    with pytest.raises(StateConflictError):
        ensure_transition(TaskStatus.DESIGNING, TaskStatus.PENDING_SOLUTION_APPROVAL)
    ensure_transition(
        TaskStatus.DESIGNING, TaskStatus.PENDING_SOLUTION_APPROVAL, approval_id="ap-1"
    )


def test_leaving_gate_requires_approval_record_except_cancel() -> None:
    assert requires_approval_record(TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.APPROVED)
    with pytest.raises(StateConflictError):
        ensure_transition(TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.APPROVED)
    ensure_transition(TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.APPROVED, approval_id="ap-1")
    # 人工取消不依赖审批记录
    assert not requires_approval_record(TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.CANCELLED)
    ensure_transition(TaskStatus.PENDING_SOLUTION_APPROVAL, TaskStatus.CANCELLED)


def test_human_actions() -> None:
    assert target_for_action(TaskAction.START, TaskStatus.CREATED) is TaskStatus.CONTEXT_LOADING
    assert target_for_action(TaskAction.CANCEL, TaskStatus.ANALYZING) is TaskStatus.CANCELLED
    assert target_for_action(TaskAction.RESUME, TaskStatus.BLOCKED) is TaskStatus.ANALYZING

    with pytest.raises(StateConflictError):
        target_for_action(TaskAction.START, TaskStatus.ANALYZING)
    with pytest.raises(StateConflictError):
        target_for_action(TaskAction.RESUME, TaskStatus.CREATED)
    with pytest.raises(StateConflictError):
        target_for_action(TaskAction.CANCEL, TaskStatus.COMPLETED)


def test_parse_status() -> None:
    assert parse_status("blocked") is TaskStatus.BLOCKED
    with pytest.raises(InvalidArgumentError):
        parse_status("unknown")
