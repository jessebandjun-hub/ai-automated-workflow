"""Architect Agent（P3-1）：基于分析结论与证据产出可审批的技术方案（docs/02 第 3.5 节）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from packages.schemas.agent import AgentOutputBase
from services.agents.base import AgentSpec


class SolutionFileChange(BaseModel):
    """方案涉及的文件与改动类型；修改范围必须可枚举。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    change_type: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class SolutionStep(BaseModel):
    """实施步骤：按顺序执行的动作与目标。"""

    model_config = ConfigDict(extra="forbid")

    order: int = Field(ge=1)
    action: str = Field(min_length=1)
    target: str = Field(min_length=1)


class SolutionImpact(BaseModel):
    """影响范围：范围、兼容性、性能与安全。"""

    model_config = ConfigDict(extra="forbid")

    scope: str = Field(min_length=1)
    compatibility: str = Field(min_length=1)
    performance: str = Field(min_length=1)
    security: str = Field(min_length=1)


class SolutionTestStrategy(BaseModel):
    """测试策略与验证方式。"""

    model_config = ConfigDict(extra="forbid")

    unit: list[str] = Field(default_factory=list)
    integration: list[str] = Field(default_factory=list)
    manual: list[str] = Field(default_factory=list)


class SolutionRisk(BaseModel):
    """风险项与缓解措施。"""

    model_config = ConfigDict(extra="forbid")

    item: str = Field(min_length=1)
    mitigation: str = Field(min_length=1)


class SolutionPlan(BaseModel):
    """技术方案正文；结构与 solutions.content 对应。"""

    model_config = ConfigDict(extra="forbid")

    overview: str = Field(min_length=1)
    approach: str = Field(min_length=1)
    files_to_modify: list[SolutionFileChange] = Field(min_length=1)
    steps: list[SolutionStep] = Field(min_length=1)
    impact: SolutionImpact
    test_strategy: SolutionTestStrategy
    risk_level: str = Field(min_length=1, max_length=16)
    risks: list[SolutionRisk] = Field(default_factory=list)
    rollback: str = Field(min_length=1)


class ArchitectOutput(AgentOutputBase):
    """方案设计输出：方案正文 + 是否需要额外人工确认。

    平台始终强制人工审批；requires_human_confirmation 只用于审批提示。
    """

    solution: SolutionPlan
    requires_human_confirmation: bool = True


ARCHITECT_SPEC = AgentSpec(
    name="architect",
    output_model=ArchitectOutput,
    stage="design",
)
