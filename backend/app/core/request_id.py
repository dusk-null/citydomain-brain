"""requestId 中间件：所有响应带 X-Request-Id，请求状态挂 request.state.request_id。"""

from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        supplied = request.headers.get("X-Request-Id", "").strip()
        # 只接受合理长度的外部 requestId，防止日志注入
        if supplied and len(supplied) <= 64 and all(c.isalnum() or c in "-_." for c in supplied):
            request_id = supplied
        else:
            request_id = f"req_{uuid.uuid4().hex[:16]}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response
