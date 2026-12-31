"""Agent 基类：Prompt 加载、输出 Schema 校验、格式错误重试、token 统计与 agent_runs 落库。

对应 docs/02 第 2/3 节与 docs/05 P2-5。工具调用由 Tool Gateway 负责，本模块不直接访问外部系统。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from packages.common.errors import AppError, NotFoundError
from packages.prompts import PROMPTS_DIR, build_system_prompt
from packages.schemas.agent import AgentOutputBase
from services.agents.errors import AgentOutputInvalidError
from services.model_gateway.budget import TaskBudget
from services.model_gateway.gateway import ModelGateway, ModelRequest
from services.model_gateway.router import ModelTier
from services.model_gateway.usage import UsageRecord, aggregate_usage
from services.observability import get_logger

logger = get_logger("services.agents.base")

# docs/02：输出格式错误按「格式错误」重试，最多 2 次
MAX_FORMAT_RETRIES = 2
RUN_STATUS_RUNNING = "running"
RUN_STATUS_SUCCEEDED = "succeeded"
RUN_STATUS_FAILED = "failed"


@dataclass(frozen=True)
class AgentSpec:
    name: str
    output_model: type[AgentOutputBase]
    stage: str
    tier: ModelTier | None = None
    temperature: float = 0.2
    max_tokens: int | None = None

    @property
    def max_attempts(self) -> int:
        return MAX_FORMAT_RETRIES + 1


@dataclass(frozen=True)
class AgentResult:
    run_id: uuid.UUID
    output: AgentOutputBase
    token_usage: dict[str, Any]
    attempts: int
    model_name: str
    prompt_version: str


class AgentRunStore(Protocol):
    async def begin(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        agent_type: str,
        stage: str,
        prompt_version: str,
        snapshot_id: uuid.UUID | None,
        attempt: int,
        input: dict[str, Any],
    ) -> uuid.UUID: ...

    async def finish(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        model_name: str | None = None,
        model_provider: str | None = None,
        output: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        tool_calls: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None: ...


class SqlAgentRunStore:
    """基于 agent_runs 表的执行记录存储。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def begin(
        self,
        *,
        task_id: uuid.UUID,
        task_version: int,
        agent_type: str,
        stage: str,
        prompt_version: str,
        snapshot_id: uuid.UUID | None,
        attempt: int,
        input: dict[str, Any],
    ) -> uuid.UUID:
        from packages.db.models.agent import AgentRun

        row = AgentRun(
            task_id=task_id,
            task_version=task_version,
            agent_type=agent_type,
            stage=stage,
            prompt_version=prompt_version,
            snapshot_id=snapshot_id,
            status=RUN_STATUS_RUNNING,
            attempt=attempt,
            input=input,
        )
        self._session.add(row)
        await self._session.flush()
        # 当前阶段最多产生一次 Agent Run，保存点回滚时仍能保留已计费用量。
        self._session.info["stage_run"] = row
        return row.id

    async def finish(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        model_name: str | None = None,
        model_provider: str | None = None,
        output: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        tool_calls: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        from packages.db.models.agent import AgentRun

        row = await self._session.get(AgentRun, run_id)
        if row is None:
            raise NotFoundError("Agent Run 不存在", details={"run_id": str(run_id)})
        row.status = status
        row.model_name = model_name
        row.model_provider = model_provider
        row.output = output
        row.token_usage = token_usage or {}
        row.tool_calls = tool_calls
        row.error_code = error_code
        row.error_message = error_message
        row.finished_at = datetime.now(UTC)
        await self._session.flush()


class AgentRunner:
    """执行单个 Agent：拼接 Prompt → 调模型 → 校验输出 → 落 agent_runs。"""

    def __init__(
        self,
        *,
        gateway: ModelGateway,
        store: AgentRunStore,
        prompt_directory: Path = PROMPTS_DIR,
    ) -> None:
        self._gateway = gateway
        self._store = store
        self._prompt_directory = prompt_directory

    async def run(
        self,
        *,
        spec: AgentSpec,
        task_id: uuid.UUID,
        task_version: int,
        payload: dict[str, Any],
        snapshot_id: uuid.UUID | None = None,
        privacy_level: str = "standard",
        budget: TaskBudget | None = None,
        tool_calls: int = 0,
    ) -> AgentResult:
        prompt = build_system_prompt(spec.name, self._prompt_directory)
        run_id = await self._store.begin(
            task_id=task_id,
            task_version=task_version,
            agent_type=spec.name,
            stage=spec.stage,
            prompt_version=prompt.version,
            snapshot_id=snapshot_id,
            attempt=1,
            input=payload,
        )
        schema = json.dumps(
            spec.output_model.model_json_schema(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        system_content = (
            f"{prompt.body}\n\n"
            "【输出 JSON Schema】\n"
            f"只返回符合以下 JSON Schema 的 JSON 对象，不得增删字段或改变字段类型：\n{schema}"
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)},
        ]
        records: list[UsageRecord] = []
        last_error = ""

        try:
            for attempt in range(1, spec.max_attempts + 1):
                response = await self._gateway.complete(
                    ModelRequest(
                        messages=messages,
                        stage=spec.stage,
                        tier=spec.tier,
                        privacy_level=privacy_level,
                        temperature=spec.temperature,
                        max_tokens=spec.max_tokens,
                        budget=budget,
                    )
                )
                records.extend(response.records)
                if budget is not None:
                    budget = replace(budget, token_used=budget.token_used + response.usage.total)
                try:
                    output = self._parse_output(spec, response.content)
                except ValueError as exc:
                    last_error = str(exc)
                    logger.warning(
                        "agent_output_invalid", agent=spec.name, attempt=attempt, error=last_error
                    )
                    if attempt == spec.max_attempts:
                        raise AgentOutputInvalidError(
                            "Agent 输出不符合 Schema",
                            details={
                                "agent": spec.name,
                                "attempts": attempt,
                                "error": last_error,
                            },
                        ) from exc
                    messages = self._append_correction(messages, response.content, last_error)
                    continue

                usage = aggregate_usage(records)
                await self._store.finish(
                    run_id,
                    status=RUN_STATUS_SUCCEEDED,
                    model_name=response.model.name,
                    model_provider=response.model.provider,
                    output=output.model_dump(mode="json"),
                    token_usage=usage,
                    tool_calls=tool_calls,
                )
                return AgentResult(
                    run_id=run_id,
                    output=output,
                    token_usage=usage,
                    attempts=attempt,
                    model_name=response.model.name,
                    prompt_version=prompt.version,
                )
        except AppError as exc:
            await self._store.finish(
                run_id,
                status=RUN_STATUS_FAILED,
                token_usage=aggregate_usage(records),
                tool_calls=tool_calls,
                error_code=exc.code,
                error_message=exc.message,
            )
            raise
        except Exception as exc:
            await self._store.finish(
                run_id,
                status=RUN_STATUS_FAILED,
                token_usage=aggregate_usage(records),
                tool_calls=tool_calls,
                error_code="INTERNAL_ERROR",
                error_message=type(exc).__name__,
            )
            raise

        raise AgentOutputInvalidError(
            "Agent 输出不符合 Schema", details={"agent": spec.name, "error": last_error}
        )

    @staticmethod
    def _parse_output(spec: AgentSpec, content: str) -> AgentOutputBase:
        output = spec.output_model.model_validate(json.loads(content))
        if output.agent != spec.name:
            raise ValueError(f"agent 字段必须为 {spec.name}，实际为 {output.agent}")
        return output

    @staticmethod
    def _append_correction(
        messages: Sequence[dict[str, str]], raw_output: str, error: str
    ) -> list[dict[str, str]]:
        """把非法输出与错误原因回传，要求模型只返回符合 Schema 的 JSON。"""
        return [
            *messages,
            {"role": "assistant", "content": raw_output},
            {
                "role": "user",
                "content": (
                    f"输出格式错误：{error}。只返回符合约定 JSON Schema 的 JSON，不要包含多余文本。"
                ),
            },
        ]
