"""统一异常与错误响应。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# 《04/05 文档》定义的建议错误码 + 本实现补充的明确错误码
ERROR_CODES: dict[str, str] = {
    "INVALID_REQUEST": "请求参数不合法",
    "REGION_NOT_FOUND": "区域无法解析",
    "INVALID_GEOMETRY": "几何无效",
    "UNSUPPORTED_COORDINATE_SYSTEM": "坐标体系不支持",
    "COORDINATE_TRANSFORM_FAILED": "坐标转换失败",
    "DATA_PROVIDER_ERROR": "外部数据源异常",
    "DATA_INSUFFICIENT": "数据不足以支持目标分析",
    "ANALYSIS_CONFIG_INVALID": "分析参数不合法",
    "TASK_NOT_FOUND": "任务不存在",
    "TASK_NOT_CANCELLABLE": "当前任务不可取消",
    "AGENT_EXECUTION_FAILED": "Agent 工作流失败",
    "SPATIAL_ANALYSIS_FAILED": "空间分析失败",
    "OPTIMIZATION_FAILED": "优化求解失败",
    "INTERNAL_ERROR": "未预期内部错误",
    "UNSUPPORTED_APPLICATION": "不支持的行业应用",
    "CLARIFICATION_NOT_REQUIRED": "当前任务不需要澄清",
    "RESULT_NOT_READY": "任务结果尚未就绪",
    "LAYER_NOT_FOUND": "图层不存在",
}


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        status_code: int = 400,
    ) -> None:
        self.code = code
        self.message = message or ERROR_CODES.get(code, code)
        self.details = details or {}
        self.status_code = status_code
        super().__init__(self.message)


class TaskCancelledError(Exception):
    """协作式取消信号：在执行检查点抛出，由执行器转为 CANCELLED 终态。"""


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


def _error_body(request: Request, code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "success": False,
        "code": code,
        "message": message,
        "details": details or {},
        "requestId": _request_id(request),
    }


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=_error_body(request, exc.code, exc.message, exc.details))


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for err in exc.errors():
        errors.append(
            {
                "loc": [str(p) for p in err.get("loc", [])],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return JSONResponse(
        status_code=422,
        content=_error_body(request, "INVALID_REQUEST", "请求参数不合法", {"errors": errors}),
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "INVALID_REQUEST"}.get(exc.status_code, "INVALID_REQUEST")
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body(request, code, str(exc.detail)),
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error requestId=%s: %s", _request_id(request), exc)
    return JSONResponse(
        status_code=500,
        content=_error_body(request, "INTERNAL_ERROR", ERROR_CODES["INTERNAL_ERROR"]),
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
