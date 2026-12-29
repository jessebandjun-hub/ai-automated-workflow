"""FastAPI 应用入口。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response
from sqlalchemy import text

from apps.api.errors import register_exception_handlers
from apps.api.middleware import AuditMiddleware, RequestContextMiddleware
from apps.api.routes import (
    agents,
    approvals,
    audit,
    auth,
    executions,
    models,
    projects,
    tasks,
    webhooks_dingtalk,
)
from packages.common.config import get_settings
from packages.common.redis_client import create_redis_client
from packages.db.session import dispose_engine, get_session_factory
from services.observability import configure_logging, get_logger, render_metrics, setup_tracing

logger = get_logger("apps.api.main")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    app = FastAPI(
        title="Enterprise Dev Agent",
        version="0.1.0",
        description="企业研发 Agent 调度平台",
        lifespan=lifespan,
    )

    register_exception_handlers(app)
    # 后添加的中间件位于最外层：RequestContext 包裹 Audit
    app.add_middleware(AuditMiddleware)
    app.add_middleware(RequestContextMiddleware)
    setup_tracing(app, service_name="eda-api")

    app.include_router(auth.router, prefix=f"{API_PREFIX}/auth", tags=["Auth"])
    app.include_router(projects.router, prefix=f"{API_PREFIX}/projects", tags=["Projects"])
    app.include_router(tasks.router, prefix=f"{API_PREFIX}/tasks", tags=["Tasks"])
    app.include_router(approvals.router, prefix=f"{API_PREFIX}/approvals", tags=["Approvals"])
    app.include_router(executions.router, prefix=f"{API_PREFIX}/tasks", tags=["Executions"])
    app.include_router(agents.router, prefix=f"{API_PREFIX}/agents", tags=["Agents"])
    app.include_router(models.router, prefix=f"{API_PREFIX}/models", tags=["Models"])
    app.include_router(audit.router, prefix=API_PREFIX, tags=["Observability"])
    app.include_router(
        webhooks_dingtalk.router,
        prefix=f"{API_PREFIX}/webhooks/dingtalk",
        tags=["DingTalk"],
    )

    @app.get("/health", tags=["System"], summary="健康检查")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "enterprise-dev-agent"}

    @app.get("/ready", tags=["System"], summary="就绪检查")
    async def ready(response: Response) -> dict[str, Any]:
        checks: dict[str, str] = {}

        try:
            async with get_session_factory()() as session:
                await session.execute(text("SELECT 1"))
            checks["postgres"] = "ok"
        except Exception as exc:
            checks["postgres"] = f"error: {type(exc).__name__}"

        client = create_redis_client(settings.redis_url)
        try:
            await client.ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {type(exc).__name__}"
        finally:
            await client.aclose()

        is_ready = all(value == "ok" for value in checks.values())
        if not is_ready:
            response.status_code = 503
        return {"status": "ready" if is_ready else "not_ready", "checks": checks}

    if settings.metrics_enabled:

        @app.get("/metrics", tags=["System"], summary="Prometheus 指标")
        async def metrics() -> Response:
            body, content_type = render_metrics()
            return Response(content=body, media_type=content_type)

    return app


app = create_app()
