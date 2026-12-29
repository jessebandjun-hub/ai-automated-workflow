"""工具网关：Agent 唯一出口（docs/02 第 4 节）。"""

from services.tool_gateway.audit import AuditSink, SqlAuditSink, ToolAuditRecord
from services.tool_gateway.dispatcher import ToolGateway, ToolRuntime
from services.tool_gateway.errors import ToolError
from services.tool_gateway.permissions import AgentConfig, load_agent_configs
from services.tool_gateway.rate_limit import RunBudget, SlidingWindowLimiter
from services.tool_gateway.registry import (
    REGISTRY,
    ToolContext,
    ToolRequest,
    ToolResponse,
    ToolSpec,
)

__all__ = [
    "REGISTRY",
    "AgentConfig",
    "AuditSink",
    "RunBudget",
    "SlidingWindowLimiter",
    "SqlAuditSink",
    "ToolAuditRecord",
    "ToolContext",
    "ToolError",
    "ToolGateway",
    "ToolRequest",
    "ToolResponse",
    "ToolRuntime",
    "ToolSpec",
    "load_agent_configs",
]
