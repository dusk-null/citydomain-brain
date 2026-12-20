"""自然语言地图定位的确定性命令解析与地点搜索应用服务。

只负责“地图定位到地点”：不创建区域草稿、不创建任务、不调用 LLM、不触碰确认授权状态。
地点搜索复用 AMap Provider 的 /place/text（GCJ-02），在本服务内转为 WGS84 供双地图引擎使用。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.application.ports import PlaceSearchPort, RegionStorePort
from app.domain.map_location import PlaceCandidate
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84

_PREFIX = re.compile(
    r"^\s*(?:(?:请|麻烦|帮我|给我|我想|我要|可以|能不能|能否)\s*)*"
    r"(?:重新定位到|重新定位|定位到|定位|导航到|导航|带我去|带我到|移动到|跳到|跳转到|前往)\s*(?P<query>.+?)\s*$"
)
_ANALYSIS_MARKERS = (
    "分析", "覆盖", "推荐", "选址", "服务半径", "半径", "多少家", "几家", "候选",
    "优化", "需求", "设施", "药店", "药房", "医院", "学校", "便利店", "充电桩",
    "消防站", "公共厕所",
)
_RELATIVE_PREFIXES = ("附近的", "附近", "周边的", "周边", "周围的", "周围", "离我近的")
_USER_CURRENT_QUERIES = (
    "当前位置", "我的位置", "我现在的位置", "我现在位置", "我当前的位置",
    "我所在的位置", "我所在位置", "我这里", "我的定位", "当前定位",
)
_GENERIC_PLACE_WORDS = (
    "万达广场", "广场", "火车站", "火车", "汽车站", "医院", "学校", "大学", "公园",
    "酒店", "宾馆", "商场", "超市", "银行", "市场", "车站",
)


@dataclass(frozen=True)
class MapLocationCommand:
    query: str
    relative: bool = False
    user_current: bool = False


@dataclass(frozen=True)
class MapLocationCandidate:
    location_name: str
    formatted_address: str
    longitude: float
    latitude: float
    zoom: float = 16.0
    provider: str = "AMAP"
    data_source: str = "AMAP_POI_TEXT"
    coordinate_system: str = "WGS84"
    city: str | None = None
    district: str | None = None

    def ui_dump(self) -> dict:
        return {
            "locationName": self.location_name,
            "formattedAddress": self.formatted_address,
            "longitude": self.longitude,
            "latitude": self.latitude,
            "zoom": self.zoom,
            "provider": self.provider,
            "dataSource": self.data_source,
            "coordinateSystem": self.coordinate_system,
            "city": self.city,
            "district": self.district,
        }


@dataclass(frozen=True)
class MapLocationResult:
    status: str  # LOCATED | AMBIGUOUS | NOT_FOUND
    query: str
    selected: MapLocationCandidate | None = None
    candidates: tuple[MapLocationCandidate, ...] = ()


def parse_map_location_command(prompt: str) -> MapLocationCommand | None:
    """识别纯地图定位请求；分析/设施搜索/范围请求返回 None，交给原有分析链路。"""
    text = (prompt or "").strip()
    if not text or any(marker in text for marker in _ANALYSIS_MARKERS):
        return None
    match = _PREFIX.match(text)
    if match is None:
        return None
    query = re.sub(r"[吧啊呀。.!！?？]+$", "", match.group("query").strip()).strip()
    if not query or any(marker in query for marker in _ANALYSIS_MARKERS):
        return None
    relative = False
    for prefix in _RELATIVE_PREFIXES:
        if query.startswith(prefix):
            query = query[len(prefix):].strip()
            relative = True
            break
    if not query:
        return None
    return MapLocationCommand(
        query=query,
        relative=relative,
        user_current=any(phrase in query for phrase in _USER_CURRENT_QUERIES),
    )


def _norm(value: str | None) -> str:
    return re.sub(r"[\s()（）·]+", "", str(value or ""))


class MapLocationService:
    def __init__(self, *, places: PlaceSearchPort, region_store: RegionStorePort) -> None:
        self.places = places
        self.region_store = region_store

    def locate(
        self,
        command: MapLocationCommand,
        *,
        region_id: str | None = None,
        user_location: dict | None = None,
    ) -> MapLocationResult:
        if command.user_current:
            return self._locate_user_current(command, user_location)
        city: str | None = None
        if command.relative and region_id:
            region = self.region_store.get_region(region_id)
            if region is not None:
                city = region.city or (region.name if region.name and region.name.endswith("市") else None)
        raw: list[PlaceCandidate] = self.places.search_places(
            command.query,
            city=city if command.relative else None,
            limit=8,
        )
        candidates: list[MapLocationCandidate] = []
        seen: set[tuple[str, float, float]] = set()
        for item in raw:
            try:
                wgs_lng, wgs_lat = gcj02_to_wgs84(float(item.longitude), float(item.latitude))
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(wgs_lng) and math.isfinite(wgs_lat)):
                continue
            if not (-180 <= wgs_lng <= 180 and -90 <= wgs_lat <= 90):
                continue
            key = (_norm(item.name), round(wgs_lng, 6), round(wgs_lat, 6))
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                MapLocationCandidate(
                    location_name=item.name,
                    formatted_address=item.formatted_address,
                    longitude=round(wgs_lng, 8),
                    latitude=round(wgs_lat, 8),
                    provider=item.provider,
                    data_source=item.data_source,
                    city=item.city,
                    district=item.district,
                )
            )
            if len(candidates) >= 5:
                break
        if not candidates:
            return MapLocationResult(status="NOT_FOUND", query=command.query)

        query_norm = _norm(command.query)
        exact = [
            item
            for item in candidates
            if _norm(item.location_name) == query_norm
            or _norm(f"{item.city or ''}{item.location_name}") == query_norm
        ]
        generic = any(word in command.query for word in _GENERIC_PLACE_WORDS)
        force_ambiguous = command.relative and not city
        selected: MapLocationCandidate | None = None
        if not force_ambiguous and len(candidates) == 1:
            selected = candidates[0]
        elif not force_ambiguous and len(exact) == 1 and not generic:
            selected = exact[0]
        if selected is not None:
            return MapLocationResult(status="LOCATED", query=command.query, selected=selected, candidates=tuple(candidates))
        return MapLocationResult(status="AMBIGUOUS", query=command.query, candidates=tuple(candidates))

    @staticmethod
    def _locate_user_current(command: MapLocationCommand, user_location: dict | None) -> MapLocationResult:
        if not isinstance(user_location, dict):
            return MapLocationResult(status="LOCATION_REQUIRED", query=command.query)
        try:
            longitude = float(user_location.get("longitude"))
            latitude = float(user_location.get("latitude"))
            accuracy = float(user_location.get("accuracy") or 0.0)
        except (TypeError, ValueError):
            return MapLocationResult(status="LOCATION_INVALID", query=command.query)
        if not (
            math.isfinite(longitude)
            and math.isfinite(latitude)
            and -180 <= longitude <= 180
            and -90 <= latitude <= 90
        ):
            return MapLocationResult(status="LOCATION_INVALID", query=command.query)
        if not math.isfinite(accuracy) or accuracy < 0 or accuracy > 5000:
            return MapLocationResult(status="LOCATION_ACCURACY_INSUFFICIENT", query=command.query)
        selected = MapLocationCandidate(
            location_name="我的位置",
            formatted_address="浏览器定位（WGS84）",
            longitude=round(longitude, 8),
            latitude=round(latitude, 8),
            zoom=15.3,
            provider="BROWSER_GEOLOCATION",
            data_source="BROWSER_GEOLOCATION",
            coordinate_system="WGS84",
        )
        return MapLocationResult(status="LOCATED", query=command.query, selected=selected, candidates=(selected,))


__all__ = [
    "MapLocationCandidate",
    "MapLocationCommand",
    "MapLocationResult",
    "MapLocationService",
    "parse_map_location_command",
]
