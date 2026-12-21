"""地图地点搜索结果模型（Provider 原始坐标为 GCJ-02，Application 负责转换）。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlaceCandidate:
    name: str
    formatted_address: str
    longitude: float
    latitude: float
    coordinate_system: str = "GCJ02"
    provider: str = "AMAP"
    data_source: str = "AMAP_POI_TEXT"
    city: str | None = None
    district: str | None = None
    adcode: str | None = None
    place_id: str | None = None
    province: str | None = None


@dataclass(frozen=True)
class MapLocationIntentDecision:
    """受限 LLM 补充意图分类结果；仅 MAP_LOCATION 可进入地图定位。"""

    intent: str
    query: str = ""


@dataclass(frozen=True)
class MapLocationFollowupDecision:
    relation: str
    query: str = ""


__all__ = ["MapLocationFollowupDecision", "MapLocationIntentDecision", "PlaceCandidate"]
