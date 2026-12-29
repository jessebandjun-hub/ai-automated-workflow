"""请求上下文、指标与审计中间件（纯 ASGI 实现，保证上下文变量双向可见）。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from packages.common import context
from packages.common.config import get_settings
from packages.db.models.audit import AuditLog
from packages.db.session import get_session_factory
from services.observability.logging import get_logger
from services.observability.metrics import AUDIT_WRITES, HTTP_REQUEST_DURATION, HTTP_REQUESTS
from services.observability.tracing import current_trace_id

logger = get_logger("apps.api.middleware")

AUDITED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
UNAUDITED_PATHS = frozenset({"/health", "/ready", "/metrics"})
SENSITIVE_QUERY_KEYS = frozenset({"token", "access_token", "password", "secret", "code"})


def _route_template(scope: Scope) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    return str(path) if path else str(scope.get("path", "unknown"))


def _client_ip(scope: Scope) -> str | None:
    client = scope.get("client")
    if not client:
        return None
    return str(client[0])


def _sanitized_query(scope: Scope) -> dict[str, Any]:
    query = Headers(scope=scope).get("query-string")
    if not query:
        return {}
    result: dict[str, Any] = {}
    for pair in query.split("&"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        result[key] = "***" if key.lower() in SENSITIVE_QUERY_KEYS else value
    return result


class RequestContextMiddleware:
    """生成 request_id / trace_id，记录访问日志与 HTTP 指标。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        context.set_request_context(request_id, current_trace_id() or request_id)
        started = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - started
            method = str(scope["method"])
            path = _route_template(scope)
            HTTP_REQUESTS.labels(method, path, str(status_code)).inc()
            HTTP_REQUEST_DURATION.labels(method, path).observe(duration)
            logger.info(
                "http_request",
                method=method,
                path=path,
                status=status_code,
                duration_ms=round(duration * 1000, 2),
            )
            context.reset_request_context()


class AuditMiddleware:
    """对写操作记录审计日志。审计失败不影响业务响应。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not get_settings().audit_enabled:
            await self.app(scope, receive, send)
            return

        method = str(scope["method"])
        path = str(scope.get("path", ""))
        if method not in AUDITED_METHODS or path in UNAUDITED_PATHS:
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        await self.app(scope, receive, send_wrapper)

        actor = context.get_actor()
        await self._write_audit(
            action=f"http.{method.lower()}",
            resource_type=_route_template(scope),
            actor_type=actor.type if actor else "system",
            actor_id=actor.id if actor else None,
            decision="allow" if status_code < 400 else "deny",
            arguments=_sanitized_query(scope),
            result_summary={"status": status_code},
            execution_time_ms=round((time.perf_counter() - started) * 1000),
            ip_address=_client_ip(scope),
            trace_id=context.get_trace_id(),
        )

    async def _write_audit(self, **fields: Any) -> None:
        try:
            async with get_session_factory()() as session:
                session.add(AuditLog(**fields))
                await session.commit()
            AUDIT_WRITES.labels("ok").inc()
        except Exception as exc:  # 审计失败不得影响业务响应
            AUDIT_WRITES.labels("error").inc()
            logger.error("audit_write_failed", error=str(exc), action=fields.get("action"))
