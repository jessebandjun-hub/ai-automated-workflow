"""Agent 基类：Prompt 加载、输出 Schema 校验重试、token 统计与 agent_runs 落库（docs/02 第 2/3 节）。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from packages.common.errors import InvalidArgumentError, NotFoundError
from packages.prompts import build_system_prompt, load_prompt
from packages.schemas.agent import AgentOutputBase
from services.agents.base import AgentRunner, AgentSpec
from services.agents.errors import AGENT_OUTPUT_INVALID, AgentOutputInvalidError
from services.model_gateway.budget import TaskBudget
from services.model_gateway.errors import MODEL_UNAVAILABLE, ModelUnavailableError
from services.model_gateway.gateway import ModelRequest, ModelResponse
from services.model_gateway.router import ModelSpec, ModelTier
from services.model_gateway.usage import TokenUsage, UsageRecord

MODEL = ModelSpec(name="m", provider="p", tier=ModelTier.HIGH)
SPEC = AgentSpec(name="analysis", output_model=AgentOutputBase, stage="analyze")
TASK_ID = uuid.uuid4()


class FakeGateway:
    def __init__(self, contents: list[str]) -> None:
        self._contents = list(contents)
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        usage = TokenUsage(prompt=10, completion=5)
        return ModelResponse(
            content=self._contents.pop(0),
            model=MODEL,
            usage=usage,
            records=(UsageRecord(model=MODEL, usage=usage, duration_ms=50),),
        )


class FailingGateway:
    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise ModelUnavailableError("模型不可用")


class FakeStore:
    def __init__(self) -> None:
        self.run_id = uuid.uuid4()
        self.begun: list[dict[str, Any]] = []
        self.finished: list[dict[str, Any]] = []

    async def begin(self, **kwargs: Any) -> uuid.UUID:
        self.begun.append(kwargs)
        return self.run_id

    async def finish(self, run_id: uuid.UUID, **kwargs: Any) -> None:
        self.finished.append({"run_id": run_id, **kwargs})


def valid_output(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "agent": "analysis",
        "task_id": "TASK-1001",
        "snapshot_id": "snap_1",
        "summary": "定位到 UserEdit.vue 角色回显缺陷",
        "facts": [{"statement": "角色字段未回显", "evidence_refs": ["ev_1"]}],
        "inferences": [],
        "open_questions": [],
        "confidence": 0.82,
    }
    data.update(overrides)
    return data


def dump(**overrides: Any) -> str:
    return json.dumps(valid_output(**overrides), ensure_ascii=False)


@pytest.fixture
def prompt_dir(tmp_path: Path) -> Path:
    (tmp_path / "common.md").write_text("【不可违反条款】\n1. 不得编造。", encoding="utf-8")
    (tmp_path / "analysis.md").write_text(
        "---\nversion: v3\n---\n你是代码分析 Agent。", encoding="utf-8"
    )
    return tmp_path


def test_build_system_prompt_prepends_common_clauses(prompt_dir: Path) -> None:
    document = build_system_prompt("analysis", prompt_dir)
    assert document.version == "v3"
    assert document.body.startswith("【不可违反条款】")
    assert document.body.endswith("你是代码分析 Agent。")


def test_prompt_loader_errors(prompt_dir: Path) -> None:
    with pytest.raises(NotFoundError):
        load_prompt("missing", prompt_dir)

    (prompt_dir / "no-version.md").write_text("---\n---\n正文", encoding="utf-8")
    with pytest.raises(InvalidArgumentError):
        load_prompt("no-version", prompt_dir)

    (prompt_dir / "unclosed.md").write_text("---\nversion: v1\n正文", encoding="utf-8")
    with pytest.raises(InvalidArgumentError):
        load_prompt("unclosed", prompt_dir)

    with pytest.raises(InvalidArgumentError):
        load_prompt("../analysis", prompt_dir)


async def test_runner_success_persists_run(prompt_dir: Path) -> None:
    gateway = FakeGateway([dump()])
    store = FakeStore()
    result = await AgentRunner(gateway=gateway, store=store, prompt_directory=prompt_dir).run(
        spec=SPEC, task_id=TASK_ID, task_version=1, payload={"raw_input": "问题"}
    )

    assert result.output.confidence == 0.82
    assert result.attempts == 1
    assert result.prompt_version == "v3"
    assert store.begun[0]["agent_type"] == "analysis"
    assert store.begun[0]["prompt_version"] == "v3"
    assert store.finished[0]["status"] == "succeeded"
    assert store.finished[0]["token_usage"]["total"] == 15
    assert store.finished[0]["token_usage"]["calls"] == 1
    assert gateway.requests[0].messages[0]["role"] == "system"
    assert "【不可违反条款】" in gateway.requests[0].messages[0]["content"]
    assert "【输出 JSON Schema】" in gateway.requests[0].messages[0]["content"]
    assert '"evidence_refs"' in gateway.requests[0].messages[0]["content"]


async def test_runner_retries_on_format_error_then_succeeds(prompt_dir: Path) -> None:
    gateway = FakeGateway(["这不是 JSON", dump()])
    store = FakeStore()
    result = await AgentRunner(gateway=gateway, store=store, prompt_directory=prompt_dir).run(
        spec=SPEC, task_id=TASK_ID, task_version=1, payload={}, budget=TaskBudget(100, 10)
    )

    assert gateway.requests[1].budget == TaskBudget(100, 25)
    assert result.attempts == 2
    assert len(gateway.requests) == 2
    correction = gateway.requests[1].messages[-1]
    assert correction["role"] == "user"
    assert "输出格式错误" in correction["content"]
    # 两次调用的 token 都要计入
    assert store.finished[0]["token_usage"]["calls"] == 2
    assert store.finished[0]["token_usage"]["total"] == 30


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        dump(facts=[{"statement": "缺少证据引用", "evidence_refs": []}]),
        dump(confidence=1.5),
        dump(agent="project"),
        dump(unexpected="多余字段"),
    ],
)
async def test_runner_fails_after_retry_budget(prompt_dir: Path, content: str) -> None:
    gateway = FakeGateway([content] * SPEC.max_attempts)
    store = FakeStore()

    with pytest.raises(AgentOutputInvalidError):
        await AgentRunner(gateway=gateway, store=store, prompt_directory=prompt_dir).run(
            spec=SPEC, task_id=TASK_ID, task_version=1, payload={}
        )

    assert len(gateway.requests) == SPEC.max_attempts
    assert store.finished[0]["status"] == "failed"
    assert store.finished[0]["error_code"] == AGENT_OUTPUT_INVALID


async def test_runner_records_gateway_failure(prompt_dir: Path) -> None:
    store = FakeStore()
    with pytest.raises(ModelUnavailableError):
        await AgentRunner(gateway=FailingGateway(), store=store, prompt_directory=prompt_dir).run(
            spec=SPEC, task_id=TASK_ID, task_version=1, payload={}
        )

    assert store.finished[0]["status"] == "failed"
    assert store.finished[0]["error_code"] == MODEL_UNAVAILABLE
