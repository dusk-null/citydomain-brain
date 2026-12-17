"""区域接口请求 DTO（Pydantic v2）。响应由统一 envelope 包装。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class GeocodeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    address: str = Field(..., min_length=1, max_length=200, description="地址")
    city: str | None = Field(None, max_length=100, description="城市名，用于限定范围")


class AdministrativeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(..., min_length=1, max_length=100, description="行政区名称")
    city: str | None = Field(None, max_length=100, description="上级城市名，用于消除重名")
    level: Literal["PROVINCE", "CITY", "DISTRICT"] = Field("DISTRICT", description="行政区级别")


class AddressBufferRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    address: str = Field(..., min_length=1, max_length=200)
    city: str | None = Field(None, max_length=100)
    radius_meters: float = Field(..., alias="radiusMeters", gt=0, le=50000, description="缓冲半径（米），最大 50km")


class DrawingRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    geometry: dict[str, Any] = Field(..., description="GeoJSON Polygon/MultiPolygon；Rectangle 将由后端转换为 Polygon")
    coordinate_system: str = Field(..., alias="coordinateSystem", min_length=1, max_length=16, description="WGS84 或 GCJ02")
