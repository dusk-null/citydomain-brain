"""区域领域模型。内部几何统一为 WGS84 的 Polygon/MultiPolygon。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.domain.enums import RegionType


class RegionRecord(BaseModel):
    regionId: str
    regionType: RegionType
    geometryType: Literal["Polygon", "MultiPolygon"]
    # 几何坐标语义：内部统一 WGS84 / EPSG:4326（[longitude, latitude]）
    geometry: dict[str, Any]
    coordinateSystem: str = "WGS84"
    internalCrs: str = "EPSG:4326"
    metricCrs: str = "EPSG:32650"
    # 原始输入/来源语义
    source: str = "USER"
    sourceCoordinateSystem: str = "WGS84"
    sourceCrs: str = "EPSG:4326"
    transformationApplied: list[str] = Field(default_factory=list)
    repairOperations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    areaSquareMeters: float = 0.0
    centroid: list[float] = Field(default_factory=list)  # [lon, lat] WGS84
    bbox: list[float] = Field(default_factory=list)  # [minLon, minLat, maxLon, maxLat]
    vertexCount: int = 0
    name: str | None = None
    city: str | None = None
    formattedAddress: str | None = None
    adcode: str | None = None
    radiusMeters: float | None = None
    sourceProvider: str = "USER"
    locationSource: str | None = None
    locationName: str | None = None
    locationAccuracyMeters: float | None = None
    placeId: str | None = None
    createdAt: str = ""

    def api_dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
