"""区域接口：地理编码、行政区、地址缓冲、用户绘制。路由只做 HTTP 适配。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.region import AddressBufferRequest, AdministrativeRequest, DrawingRequest, GeocodeRequest

router = APIRouter(prefix="/regions", tags=["regions"])


@router.post("/geocode")
def geocode(req: GeocodeRequest, request: Request) -> dict:
    data = container_of(request).region_service.geocode(req.address, req.city)
    return ok(request, data)


@router.post("/administrative")
def create_administrative(req: AdministrativeRequest, request: Request) -> dict:
    region = container_of(request).region_service.create_administrative(req.name, req.city, req.level)
    return ok(request, region.api_dump())


@router.post("/address-buffer")
def create_address_buffer(req: AddressBufferRequest, request: Request) -> dict:
    region = container_of(request).region_service.create_address_buffer(req.address, req.city, req.radius_meters)
    return ok(request, region.api_dump())


@router.post("/drawing")
def create_drawing(req: DrawingRequest, request: Request) -> dict:
    region = container_of(request).region_service.create_drawing(req.geometry, req.coordinate_system)
    return ok(request, region.api_dump())
