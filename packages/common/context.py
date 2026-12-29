"""请求级上下文：request_id / trace_id / 操作者，供日志与审计使用。"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

ActorType = Literal["user", "agent", "system"]

_request_id: ContextVar[str | None] = ContextVar("eda_request_id", default=None)
_trace_id: ContextVar[str | None] = ContextVar("eda_trace_id", default=None)


@dataclass(frozen=True)
class Actor:
    type: ActorType
    id: str
    name: str | None = None


_actor: ContextVar[Actor | None] = ContextVar("eda_actor", default=None)


def set_request_context(request_id: str, trace_id: str) -> None:
    _request_id.set(request_id)
    _trace_id.set(trace_id)


def get_request_id() -> str | None:
    return _request_id.get()


def get_trace_id() -> str | None:
    return _trace_id.get()


def set_actor(actor: Actor | None) -> None:
    _actor.set(actor)


def get_actor() -> Actor | None:
    return _actor.get()


def reset_request_context() -> None:
    _request_id.set(None)
    _trace_id.set(None)
    _actor.set(None)
