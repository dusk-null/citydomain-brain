"""区域接口：仅保留地图用户绘制（精确设置表单及对应后端路由已移除；地点解析走 Agent 对话）。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.region import DrawingRequest

router = APIRouter(prefix="/regions", tags=["regions"])


@router.post("/drawing")
def create_drawing(req: DrawingRequest, request: Request) -> dict:
    region = container_of(request).region_service.create_drawing(req.geometry, req.coordinate_system)
    return ok(request, region.api_dump())
