"""Analysis Agent（P2-7）：基于检索证据产出结构化分析结论（docs/02 第 2 节）。"""

from __future__ import annotations

from pydantic import Field

from packages.schemas.agent import AgentOutputBase
from services.agents.base import AgentSpec


class AnalysisOutput(AgentOutputBase):
    """分析结论：根因、影响面与建议动作；事实必须引用证据。"""

    root_cause: str = Field(min_length=1)
    impact: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)


ANALYSIS_SPEC = AgentSpec(
    name="analysis",
    output_model=AnalysisOutput,
    stage="analyzing",
)
