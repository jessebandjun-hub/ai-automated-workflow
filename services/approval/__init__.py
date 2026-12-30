"""方案审批闸门：审批单、方案版本与审批服务（docs/05 P3-2/P3-4）。"""

from services.approval.memory import InMemoryApprovalRepository, InMemorySolutionRepository
from services.approval.repository import (
    APPROVAL_TYPE_SOLUTION,
    DECISION_APPROVED,
    DECISION_PENDING,
    DECISION_REJECTED,
    SOLUTION_STATUS_PENDING,
    ApprovalInfo,
    ApprovalRepository,
    SolutionInfo,
    SolutionRepository,
)
from services.approval.service import (
    STAGE_SOLUTION_APPROVAL,
    ApprovalAction,
    ApprovalService,
    ApproverIdentity,
    ensure_can_approve,
    solution_approval_key,
)
from services.approval.sql import SqlApprovalRepository, SqlSolutionRepository

__all__ = [
    "APPROVAL_TYPE_SOLUTION",
    "DECISION_APPROVED",
    "DECISION_PENDING",
    "DECISION_REJECTED",
    "SOLUTION_STATUS_PENDING",
    "STAGE_SOLUTION_APPROVAL",
    "ApprovalAction",
    "ApprovalInfo",
    "ApprovalRepository",
    "ApprovalService",
    "ApproverIdentity",
    "InMemoryApprovalRepository",
    "InMemorySolutionRepository",
    "SolutionInfo",
    "SolutionRepository",
    "SqlApprovalRepository",
    "SqlSolutionRepository",
    "ensure_can_approve",
    "solution_approval_key",
]
