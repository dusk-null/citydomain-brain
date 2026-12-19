"""区域接口请求 DTO（Pydantic v2）。响应由统一 envelope 包装。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DrawingRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    geometry: dict[str, Any] = Field(..., description="GeoJSON Polygon/MultiPolygon；Rectangle 将由后端转换为 Polygon")
    coordinate_system: str = Field(..., alias="coordinateSystem", min_length=1, max_length=16, description="WGS84 或 GCJ02")
