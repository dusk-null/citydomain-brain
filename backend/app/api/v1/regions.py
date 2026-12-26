"""区域接口：仅保留地图用户绘制（精确设置表单及对应后端路由已移除；地点解析走 Agent 对话）。"""

from __future__ import annotations

from fastapi import APIRouter, Path, Request

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.region import DrawingRequest

router = APIRouter(prefix="/regions", tags=["regions"])


@router.post("/drawing")
def create_drawing(req: DrawingRequest, request: Request) -> dict:
    region = container_of(request).region_service.create_drawing(req.geometry, req.coordinate_system)
    return ok(request, region.api_dump())


@router.get("/{region_id}/detail")
def get_region(request: Request, region_id: str = Path(..., pattern=r"^region_[A-Za-z0-9_]+$")) -> dict:
    """Restore the saved region geometry when reopening a historical task."""
    region = container_of(request).region_service.get_region(region_id)
    return ok(request, region.api_dump())
