"""统一成功响应封装。"""

from __future__ import annotations

from typing import Any

from fastapi import Request


def ok(request: Request, data: Any) -> dict[str, Any]:
    return {
        "success": True,
        "data": data,
        "requestId": getattr(request.state, "request_id", ""),
    }
