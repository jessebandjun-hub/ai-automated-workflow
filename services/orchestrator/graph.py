"""LangGraph 编排（P2-8）：把闭环步骤编排成状态图，并支持检查点。

节点复用 AnalysisLoop 的步骤实现；图状态只保留可序列化字段，
不可序列化的运行期对象（项目、Git 提供者、证据、结果）通过 config.configurable 传递，
不写入检查点。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from packages.common.errors import AppError
from services.observability import get_logger
from services.orchestrator.analysis_loop import AnalysisLoop, AnalysisLoopResult, LoopContext
from services.orchestrator.errors import LoopStepError
from services.task.state_machine import TaskStatus

logger = get_logger("services.orchestrator.graph")

NODE_PREPARE = "prepare"
NODE_RESUME_CONTEXT = "resume_context"
NODE_LOAD_CONTEXT = "load_context"
NODE_ANALYZE = "analyze"
NODE_FINALIZE = "finalize"
NODE_DESIGN = "design"
NODE_REQUEST_APPROVAL = "request_approval"
NODE_FAIL = "fail"
ROUTE_CONTINUE = "continue"
ROUTE_FAIL = "fail"
ROUTE_END = "end"


class GraphState(TypedDict, total=False):
    """图状态：全部可序列化，便于写入检查点。"""

    task_ref: str
    actor_id: str | None
    resume: bool
    stage: str
    error: str | None
    snapshot_id: str | None
    evidence_count: int
    final_status: str | None


@dataclass
class LoopRuntime:
    """运行期对象：承载不可序列化的上下文、结果与异常。"""

    task_ref: str
    actor_id: str | None = None
    context: LoopContext | None = None
    result: AnalysisLoopResult | None = None
    error: Exception | None = None


def _runtime_of(config: RunnableConfig) -> LoopRuntime:
    runtime = config["configurable"]["runtime"]
    if not isinstance(runtime, LoopRuntime):
        raise LoopStepError("缺少编排运行期对象", details={"configurable": "runtime"})
    return runtime


def _route(state: GraphState) -> str:
    return ROUTE_FAIL if state.get("error") else ROUTE_CONTINUE


def _entry_route(state: GraphState) -> str:
    """入口：续跑走 resume_context（任务已在 analyzing），否则走 prepare。"""
    return NODE_RESUME_CONTEXT if state.get("resume") else NODE_PREPARE


def _finalize_route(state: GraphState) -> str:
    """finalize 之后：失败转 fail；只有任务进入 designing 才继续方案设计与审批闸门。"""
    if state.get("error"):
        return ROUTE_FAIL
    return NODE_DESIGN if state.get("final_status") == TaskStatus.DESIGNING.value else ROUTE_END


class AnalysisGraph:
    """状态图：prepare → load_context → analyze → finalize → design → request_approval，
    任一步失败即转 fail。"""

    def __init__(
        self,
        loop: AnalysisLoop,
        *,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
    ) -> None:
        self._loop = loop
        self._compiled: Any = self._build(checkpointer)

    async def run(
        self, *, task_ref: str, actor_id: str | None = None, resume: bool = False
    ) -> AnalysisLoopResult:
        """执行编排；步骤失败时任务已由步骤转 failed，异常在图结束后重新抛出。

        resume=True 用于断点续跑：任务已由人工从 blocked 恢复到 analyzing，
        入口改为 resume_context（重新加载上下文并绑定新快照）。
        """
        runtime = LoopRuntime(task_ref=task_ref, actor_id=actor_id)
        state: GraphState = {
            "task_ref": task_ref,
            "actor_id": actor_id,
            "resume": resume,
            "stage": "created",
            "error": None,
        }
        await self._compiled.ainvoke(
            state,
            config={
                "configurable": {
                    "thread_id": f"{task_ref}:resume" if resume else task_ref,
                    "runtime": runtime,
                }
            },
        )
        if runtime.error is not None:
            raise runtime.error
        if runtime.result is None:
            raise LoopStepError("编排未产出结果", details={"task": task_ref})
        return runtime.result

    def _build(self, checkpointer: BaseCheckpointSaver[Any] | None) -> Any:
        graph = StateGraph(GraphState)
        graph.add_node(NODE_PREPARE, self._prepare)
        graph.add_node(NODE_RESUME_CONTEXT, self._resume_context)
        graph.add_node(NODE_LOAD_CONTEXT, self._load_context)
        graph.add_node(NODE_ANALYZE, self._analyze)
        graph.add_node(NODE_FINALIZE, self._finalize)
        graph.add_node(NODE_DESIGN, self._design)
        graph.add_node(NODE_REQUEST_APPROVAL, self._request_approval)
        graph.add_node(NODE_FAIL, self._fail)

        graph.add_conditional_edges(
            START,
            _entry_route,
            {NODE_PREPARE: NODE_PREPARE, NODE_RESUME_CONTEXT: NODE_RESUME_CONTEXT},
        )
        graph.add_conditional_edges(
            NODE_PREPARE, _route, {ROUTE_CONTINUE: NODE_LOAD_CONTEXT, ROUTE_FAIL: NODE_FAIL}
        )
        graph.add_conditional_edges(
            NODE_RESUME_CONTEXT, _route, {ROUTE_CONTINUE: NODE_ANALYZE, ROUTE_FAIL: NODE_FAIL}
        )
        graph.add_conditional_edges(
            NODE_LOAD_CONTEXT, _route, {ROUTE_CONTINUE: NODE_ANALYZE, ROUTE_FAIL: NODE_FAIL}
        )
        graph.add_conditional_edges(
            NODE_ANALYZE, _route, {ROUTE_CONTINUE: NODE_FINALIZE, ROUTE_FAIL: NODE_FAIL}
        )
        graph.add_conditional_edges(
            NODE_FINALIZE,
            _finalize_route,
            {NODE_DESIGN: NODE_DESIGN, ROUTE_END: END, ROUTE_FAIL: NODE_FAIL},
        )
        graph.add_conditional_edges(
            NODE_DESIGN, _route, {ROUTE_CONTINUE: NODE_REQUEST_APPROVAL, ROUTE_FAIL: NODE_FAIL}
        )
        graph.add_edge(NODE_REQUEST_APPROVAL, END)
        graph.add_edge(NODE_FAIL, END)
        return graph.compile(checkpointer=checkpointer)

    # ------------------------------------------------------------------ 节点
    async def _prepare(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        try:
            runtime.context = await self._loop.prepare(
                task_ref=state["task_ref"], actor_id=state.get("actor_id")
            )
        except Exception as exc:
            return self._record_error(runtime, NODE_PREPARE, exc)
        return {"stage": NODE_PREPARE, "error": None}

    async def _resume_context(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        try:
            runtime.context = await self._loop.resume_prepare(
                task_ref=state["task_ref"], actor_id=state.get("actor_id")
            )
        except Exception as exc:
            return self._record_error(runtime, NODE_RESUME_CONTEXT, exc)
        snapshot = runtime.context.snapshot
        return {
            "stage": NODE_RESUME_CONTEXT,
            "error": None,
            "snapshot_id": snapshot.snapshot_id if snapshot is not None else None,
        }

    async def _load_context(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        context = self._require_context(runtime)
        try:
            await self._loop.load_context(context)
        except Exception as exc:
            return self._record_error(runtime, NODE_LOAD_CONTEXT, exc)
        snapshot = context.snapshot
        return {
            "stage": NODE_LOAD_CONTEXT,
            "error": None,
            "snapshot_id": snapshot.snapshot_id if snapshot is not None else None,
        }

    async def _analyze(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        context = self._require_context(runtime)
        try:
            await self._loop.analyze(context)
        except Exception as exc:
            return self._record_error(runtime, NODE_ANALYZE, exc)
        return {"stage": NODE_ANALYZE, "error": None, "evidence_count": len(context.evidence)}

    async def _finalize(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        context = self._require_context(runtime)
        try:
            runtime.result = await self._loop.finalize(context)
        except Exception as exc:
            return self._record_error(runtime, NODE_FINALIZE, exc)
        return {"stage": NODE_FINALIZE, "error": None, "final_status": runtime.result.task.status}

    async def _design(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        context = self._require_context(runtime)
        try:
            await self._loop.design(context)
        except Exception as exc:
            return self._record_error(runtime, NODE_DESIGN, exc)
        return {"stage": NODE_DESIGN, "error": None}

    async def _request_approval(self, state: GraphState, config: RunnableConfig) -> GraphState:
        runtime = _runtime_of(config)
        context = self._require_context(runtime)
        try:
            runtime.result = await self._loop.request_approval(context)
        except Exception as exc:
            return self._record_error(runtime, NODE_REQUEST_APPROVAL, exc)
        return {
            "stage": NODE_REQUEST_APPROVAL,
            "error": None,
            "final_status": runtime.result.task.status,
        }

    async def _fail(self, state: GraphState, config: RunnableConfig) -> GraphState:
        """失败节点：任务已由步骤转 failed，这里只记录日志。"""
        runtime = _runtime_of(config)
        logger.warning("analysis_graph_failed", task=runtime.task_ref, stage=state.get("stage"))
        return {"stage": NODE_FAIL}

    @staticmethod
    def _require_context(runtime: LoopRuntime) -> LoopContext:
        if runtime.context is None:
            raise LoopStepError("编排上下文缺失", details={"task": runtime.task_ref})
        return runtime.context

    @staticmethod
    def _record_error(runtime: LoopRuntime, node: str, exc: Exception) -> GraphState:
        runtime.error = exc
        code = exc.code if isinstance(exc, AppError) else "INTERNAL_ERROR"
        logger.error("analysis_graph_node_failed", node=node, task=runtime.task_ref, error=code)
        return {"stage": node, "error": code}
