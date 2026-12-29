"""统一异常处理：所有错误响应体与 docs/03 第 3.1 节一致。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from packages.common import context
from packages.common.errors import AppError
from services.observability.logging import get_logger

logger = get_logger("apps.api.errors")


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_payload(context.get_request_id()),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        error = AppError(
            "INVALID_ARGUMENT",
            "请求参数校验失败",
            400,
            details={
                "errors": [
                    {
                        "loc": [str(part) for part in item.get("loc", ())],
                        "msg": str(item.get("msg", "")),
                        "type": str(item.get("type", "")),
                    }
                    for item in exc.errors()
                ]
            },
        )
        return JSONResponse(
            status_code=400,
            content=error.to_payload(context.get_request_id()),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_error",
            error=str(exc),
            error_type=type(exc).__name__,
            path=str(request.url.path),
        )
        error = AppError("INTERNAL_ERROR", "服务内部错误", 500)
        return JSONResponse(
            status_code=500,
            content=error.to_payload(context.get_request_id()),
        )
