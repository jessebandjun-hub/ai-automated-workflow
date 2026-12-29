"""限流与单次 Agent Run 预算（docs/02 第 4.1 节，docs/04 第 5.1 节）。

限流为进程内实现：按「项目 + Agent」滑动窗口限制每分钟调用次数，
按 Agent Run 限制调用次数与累计结果大小。多进程部署时需在 P2 换为 Redis 实现。
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

from services.tool_gateway.errors import RATE_LIMITED, RESULT_TOO_LARGE, ToolError

DEFAULT_MAX_TRACKED_RUNS = 4096


class SlidingWindowLimiter:
    """滑动窗口限流：窗口内调用次数达到上限即拒绝。"""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> None:
        now = self._clock()
        bucket = self._hits.setdefault(key, deque())
        while bucket and now - bucket[0] >= self._window:
            bucket.popleft()
        if len(bucket) >= self._limit:
            raise ToolError(
                RATE_LIMITED,
                "触发限流，请退避后重试",
                details={"limit": self._limit, "window_seconds": self._window},
            )
        bucket.append(now)


@dataclass
class _RunUsage:
    calls: int = 0
    result_bytes: int = 0


class RunBudget:
    """单次 Agent Run 的工具调用次数与累计结果大小上限。"""

    def __init__(self, *, max_tracked_runs: int = DEFAULT_MAX_TRACKED_RUNS) -> None:
        self._max_tracked_runs = max_tracked_runs
        self._usage: OrderedDict[str, _RunUsage] = OrderedDict()

    def _usage_for(self, run_id: str) -> _RunUsage:
        usage = self._usage.get(run_id)
        if usage is None:
            usage = _RunUsage()
            self._usage[run_id] = usage
        self._usage.move_to_end(run_id)
        while len(self._usage) > self._max_tracked_runs:
            self._usage.popitem(last=False)
        return usage

    def check_calls(self, *, run_id: str, limit: int | None) -> None:
        if limit is None:
            return
        usage = self._usage_for(run_id)
        if usage.calls >= limit:
            raise ToolError(
                RATE_LIMITED,
                "超出单次 Agent Run 的工具调用上限",
                details={"agent_run_id": run_id, "limit": limit},
            )
        usage.calls += 1

    def add_result_bytes(self, *, run_id: str, size: int, limit: int | None) -> None:
        if limit is None:
            return
        usage = self._usage_for(run_id)
        usage.result_bytes += size
        if usage.result_bytes > limit:
            raise ToolError(
                RESULT_TOO_LARGE,
                "超出单次 Agent Run 的累计结果大小上限",
                details={"agent_run_id": run_id, "limit": limit, "used": usage.result_bytes},
            )
