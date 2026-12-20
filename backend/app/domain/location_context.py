"""统一当前位置上下文（前端选定地点 / 浏览器 GPS / 用户地址）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LocationSource = Literal["BROWSER_GPS", "MAP_POI", "ADDRESS"]


class LocationCoordinates(BaseModel):
    longitude: float = Field(..., ge=-180.0, le=180.0)
    latitude: float = Field(..., ge=-90.0, le=90.0)


class SelectedLocationContext(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    coordinates: LocationCoordinates
    coordinate_system: Literal["WGS84"] = Field(default="WGS84", alias="coordinateSystem")
    source: LocationSource
    name: str = Field(..., min_length=1, max_length=200)
    timestamp: int = Field(..., ge=0, description="Unix epoch milliseconds")
    accuracy: float | None = Field(default=None, ge=0.0, le=1_000_000.0)
    place_id: str | None = Field(default=None, alias="placeId", max_length=200)
    request_id: int | None = Field(default=None, alias="requestId")


__all__ = ["LocationCoordinates", "LocationSource", "SelectedLocationContext"]
