"""Agent 结构化输出基类（docs/02 第 2 节）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# 置信度低于该阈值时平台禁止生成可执行方案
DEFAULT_MIN_CONFIDENCE = 0.6


class Fact(BaseModel):
    """已确认事实；每项必须带证据引用。"""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1)
    evidence_refs: list[str] = Field(min_length=1)


class Inference(BaseModel):
    """推测项；必须说明依据与验证方式。"""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    verification: str = Field(min_length=1)


class AgentOutputBase(BaseModel):
    """所有 Agent 输出的公共结构；具体 Agent 通过子类扩展专属字段。"""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1, max_length=64)
    task_id: str = Field(min_length=1, max_length=64)
    snapshot_id: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1)
    facts: list[Fact]
    inferences: list[Inference]
    open_questions: list[str]
    confidence: float = Field(ge=0.0, le=1.0)
