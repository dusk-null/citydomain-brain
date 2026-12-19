from __future__ import annotations

from typing import Any

from fastapi import Request


def container_of(request: Request) -> Any:
    """从 FastAPI app.state 取外层容器；API 只调用用例，不依赖具体 Store/Provider。"""
    return request.app.state.container
