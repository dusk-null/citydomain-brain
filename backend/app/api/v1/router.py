"""v1 路由聚合。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.v1 import agent, analyses, regions, tasks
from app.core.responses import ok

router = APIRouter()
router.include_router(regions.router)
router.include_router(agent.router)
router.include_router(analyses.router)
router.include_router(tasks.router)


@router.get("/ping", tags=["meta"])
def ping(request: Request) -> dict:
    return ok(request, {"pong": True})
