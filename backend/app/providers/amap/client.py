"""高德 Web 服务 Provider。

- 返回的坐标均为高德原生 GCJ-02，必须由上层执行专用偏移转换后才能与 OSM(WGS84) 叠加。
- place/polygon 按矩形 bbox 检索并分页；bbox 不保证精确等于行政区边界，上层会按区域几何精确裁剪。
- 超时、有限重试与简单限速；任何失败都映射为 DATA_PROVIDER_ERROR，绝不静默改用 MOCK。
"""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import httpx
from shapely.geometry import Polygon, mapping
from shapely.ops import unary_union
from shapely.validation import make_valid

from app.core.config import Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.domain.events import utc_now_iso
from app.domain.map_location import PlaceCandidate
from app.domain.provenance import build_provenance

logger = logging.getLogger(__name__)

AMAP_BASE = "https://restapi.amap.com/v3"
AMAP_TRAFFIC_RECTANGLE_PATH = "/traffic/status/rectangle"
_AMAP_TRAFFIC_STATUS_MAP = {
    "畅通": "SMOOTH",
    "缓行": "SLOW",
    "拥堵": "CONGESTED",
    "严重拥堵": "SEVERE_CONGESTION",
}
# 高德交通态势接口 roads[].status 实际返回数字编码：0 未知 / 1 畅通 / 2 缓行 / 3 拥堵 / 4 严重拥堵
_AMAP_TRAFFIC_NUMERIC_STATUS = {
    "0": "UNKNOWN",
    "1": "SMOOTH",
    "2": "SLOW",
    "3": "CONGESTED",
    "4": "SEVERE_CONGESTION",
}
_AMAP_TRAFFIC_STATUS_LABELS = {"0": "未知", "1": "畅通", "2": "缓行", "3": "拥堵", "4": "严重拥堵"}
_TRAFFIC_CACHE_MAX_ENTRIES = 16


def _traffic_status_code(text: Any) -> str:
    """高德交通态势状态（数字编码或中文文本）-> 稳定英文状态码（未知保持 UNKNOWN）。"""
    raw = _clean_text(text)
    if raw in _AMAP_TRAFFIC_NUMERIC_STATUS:
        return _AMAP_TRAFFIC_NUMERIC_STATUS[raw]
    return _AMAP_TRAFFIC_STATUS_MAP.get(raw, "UNKNOWN")


def _traffic_status_text(raw: Any) -> str:
    text = _clean_text(raw)
    return _AMAP_TRAFFIC_STATUS_LABELS.get(text, text)


def _traffic_polyline(raw: Any) -> list[list[float]]:
    points: list[list[float]] = []
    for part in str(raw or "").split(";"):
        if not part or "," not in part:
            continue
        lng_s, lat_s = part.split(",", 1)
        try:
            lng, lat = float(lng_s), float(lat_s)
        except ValueError:
            continue
        if math.isfinite(lng) and math.isfinite(lat):
            points.append([lng, lat])
    return points


@dataclass
class GeocodeResult:
    longitude: float
    latitude: float
    coordinateSystem: str
    formattedAddress: str
    provider: str
    adcode: str | None = None
    city: str | None = None
    district: str | None = None
    level: str | None = None

    def api_dump(self) -> dict[str, Any]:
        return {
            "longitude": self.longitude,
            "latitude": self.latitude,
            "coordinateSystem": self.coordinateSystem,
            "formattedAddress": self.formattedAddress,
            "provider": self.provider,
            "adcode": self.adcode,
            "city": self.city,
            "district": self.district,
            "level": self.level,
        }


@dataclass
class DistrictResult:
    name: str
    adcode: str
    center_lng: float
    center_lat: float
    geometry: dict[str, Any]  # GCJ-02 Polygon/MultiPolygon
    geometry_type: str
    level: str
    coordinateSystem: str = "GCJ02"
    provider: str = "AMAP"


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "".join(str(v) for v in value if v is not None).strip()
    return str(value).strip()


def _polyline_to_union(polyline: str) -> tuple[Any, list[str]]:
    """高德行政区 polyline：多段用 | 分隔，段内为 ; 分隔的 lng,lat。返回 shapely 几何与警告。"""
    warnings: list[str] = []
    polygons: list[Polygon] = []
    for piece in polyline.split("|"):
        coords: list[tuple[float, float]] = []
        for token in piece.split(";"):
            token = token.strip()
            if not token or "," not in token:
                continue
            lng_s, lat_s = token.split(",", 1)
            try:
                coords.append((float(lng_s), float(lat_s)))
            except ValueError:
                continue
        if len(coords) < 3:
            continue
        if coords[0] != coords[-1]:
            coords.append(coords[0])
        try:
            poly = Polygon(coords)
        except Exception:  # noqa: BLE001
            continue
        if not poly.is_valid:
            try:
                poly = make_valid(poly)
            except Exception:  # noqa: BLE001
                continue
        if poly.is_empty:
            continue
        if poly.geom_type == "Polygon":
            polygons.append(poly)
        elif poly.geom_type == "MultiPolygon":
            polygons.extend(poly.geoms)
        else:
            warnings.append("行政区边界包含无法处理的几何片段，已跳过")
    if not polygons:
        return None, warnings
    merged = unary_union(polygons)
    return merged, warnings


class AmapProvider:
    name = "AMAP"

    def __init__(self, settings: Settings) -> None:
        self.key = settings.amap_web_service_key
        self.base_url = AMAP_BASE
        self.timeout = settings.amap_timeout_seconds
        self.max_retries = max(0, settings.amap_max_retries)
        self.min_interval = max(0.0, settings.amap_request_interval_seconds)
        self._throttle_lock = threading.Lock()
        self._last_request = 0.0
        self.traffic_cache_ttl_seconds = max(0.0, float(settings.walking_realtime_traffic_cache_ttl_seconds))
        self._traffic_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._traffic_cache_lock = threading.Lock()

    def _ensure_key(self) -> None:
        if not self.key:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                "高德 Web 服务 Key 未配置（AMAP_WEB_SERVICE_KEY），无法以 REAL 模式获取数据",
                {"provider": "AMAP"},
                status_code=503,
            )

    def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        self._ensure_key()
        query = dict(params)
        query["key"] = self.key
        url = f"{self.base_url}{path}"
        last_error: str = ""
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.get(url, params=query)
                if response.status_code >= 500 or response.status_code == 429:
                    last_error = f"HTTP {response.status_code}"
                    if attempt < self.max_retries:
                        time.sleep(0.3 * (2**attempt))
                        continue
                    raise AppError(
                        "DATA_PROVIDER_ERROR",
                        f"高德 API 暂时不可用：{last_error}",
                        {"provider": "AMAP", "path": path},
                        status_code=502,
                    )
                if response.status_code >= 400:
                    raise AppError(
                        "DATA_PROVIDER_ERROR",
                        f"高德 API 请求失败：HTTP {response.status_code}",
                        {"provider": "AMAP", "path": path},
                        status_code=502,
                    )
                payload = response.json()
            except AppError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries:
                    time.sleep(0.3 * (2**attempt))
                    continue
                raise AppError(
                    "DATA_PROVIDER_ERROR",
                    f"高德 API 请求超时或网络异常：{last_error}",
                    {"provider": "AMAP", "path": path, "attempts": attempt + 1},
                    status_code=502,
                ) from exc
            except ValueError as exc:
                raise AppError(
                    "DATA_PROVIDER_ERROR",
                    "高德 API 返回了无法解析的响应",
                    {"provider": "AMAP", "path": path},
                    status_code=502,
                ) from exc

            if payload.get("status") != "1":
                info = payload.get("info", "未知错误")
                infocode = str(payload.get("infocode", ""))
                # 配额/QPS/并发类错误：有限退避重试；其余业务错误立即失败，绝不静默改用 MOCK
                rate_limit_codes = {"10019", "10020", "10021", "10022", "10023", "10004"}
                if infocode in rate_limit_codes and attempt < self.max_retries:
                    time.sleep(max(0.6, self.min_interval) * (2**attempt))
                    continue
                raise AppError(
                    "DATA_PROVIDER_ERROR",
                    f"高德 API 返回错误：{info}（infocode={infocode}）",
                    {"provider": "AMAP", "path": path, "info": info, "infocode": infocode},
                    status_code=502,
                )
            return payload
        raise AppError(
            "DATA_PROVIDER_ERROR",
            f"高德 API 请求失败：{last_error}",
            {"provider": "AMAP", "path": path},
            status_code=502,
        )

    # ------------------------------------------------------------------ geocode
    def geocode(self, address: str, city: str | None = None) -> GeocodeResult:
        params: dict[str, Any] = {"address": address}
        if city:
            params["city"] = city
        payload = self._get("/geocode/geo", params)
        geocodes = payload.get("geocodes") or []
        if not geocodes:
            raise AppError(
                "REGION_NOT_FOUND",
                f"未找到地址：{address}" + (f"（{city}）" if city else ""),
                {"address": address, "city": city, "provider": "AMAP"},
                status_code=404,
            )
        item = geocodes[0]
        location = _clean_text(item.get("location"))
        if "," not in location:
            raise AppError("COORDINATE_TRANSFORM_FAILED", "高德地理编码未返回有效坐标", {"provider": "AMAP"}, 502)
        lng_s, lat_s = location.split(",", 1)
        try:
            lng, lat = float(lng_s), float(lat_s)
        except ValueError as exc:
            raise AppError("COORDINATE_TRANSFORM_FAILED", "高德地理编码坐标无法解析", {"provider": "AMAP"}, 502) from exc
        result = GeocodeResult(
            longitude=lng,
            latitude=lat,
            coordinateSystem="GCJ02",
            formattedAddress=_clean_text(item.get("formatted_address")) or address,
            provider="AMAP",
            adcode=_clean_text(item.get("adcode")) or None,
            city=_clean_text(item.get("city")) or city,
            district=_clean_text(item.get("district")) or None,
            level=_clean_text(item.get("level")) or None,
        )
        refined = self._refine_coarse_geocode(address, city, result)
        return refined or result

    def search_places(self, keyword: str, *, city: str | None = None, limit: int = 5) -> list[PlaceCandidate]:
        """关键词地点搜索，返回多个 GCJ-02 候选（不自动替用户选择歧义地点）。"""
        text = (keyword or "").strip()
        if not text:
            return []
        size = max(1, min(int(limit or 5), 25))
        params: dict[str, Any] = {"keywords": text, "offset": size, "page": 1, "extensions": "base"}
        if city:
            params["city"] = city
            params["citylimit"] = "true"
        payload = self._get("/place/text", params)
        candidates: list[PlaceCandidate] = []
        for poi in payload.get("pois") or []:
            location = _clean_text(poi.get("location"))
            if "," not in location:
                continue
            lng_s, lat_s = location.split(",", 1)
            try:
                lng, lat = float(lng_s), float(lat_s)
            except ValueError:
                continue
            if not (math.isfinite(lng) and math.isfinite(lat)):
                continue
            name = _clean_text(poi.get("name")) or text
            city_name = _clean_text(poi.get("cityname")) or city
            district_name = _clean_text(poi.get("adname")) or None
            parts: list[str] = []
            for part in (
                _clean_text(poi.get("pname")),
                city_name,
                district_name,
                _clean_text(poi.get("address")),
                name,
            ):
                text_part = str(part or "").strip()
                if text_part and text_part not in parts:
                    parts.append(text_part)
            candidates.append(
                PlaceCandidate(
                    name=name,
                    formatted_address="".join(parts) or name,
                    longitude=lng,
                    latitude=lat,
                    coordinate_system="GCJ02",
                    provider="AMAP",
                    data_source="AMAP_POI_TEXT",
                    city=city_name,
                    district=district_name,
                    adcode=_clean_text(poi.get("adcode")) or None,
                    place_id=_clean_text(poi.get("id")) or None,
                    province=_clean_text(poi.get("pname")) or None,
                )
            )
            if len(candidates) >= size:
                break
        return candidates

    # 具体地物关键词：当 geocode 返回省/市/区县级粗粒度时，改用高德 POI 文本搜索定位到真实兴趣点
    _PLACE_KEYWORDS = (
        "大学", "学院", "学校", "中学", "小学", "幼儿园", "医院", "诊所", "站", "机场", "码头",
        "公园", "广场", "大厦", "大楼", "中心", "酒店", "宾馆", "小区", "社区", "村", "校区",
        "馆", "园", "路", "街", "巷", "号", "桥", "市场", "商场", "银行",
    )

    def _refine_coarse_geocode(self, address: str, city: str | None, result: GeocodeResult) -> GeocodeResult | None:
        """geocode 对“河南师范大学”这类具体地物可能只返回“河南省”省级粗点；用 POI 文本搜索纠正到真实地点。

        仅当 geocode 级别为省/市/区县（粗粒度）且地址含具体地物关键词时触发；纯行政区查询（如“南山区”）不改变。
        POI 搜索失败/为空时保留原 geocode 结果并记录日志（不伪造新坐标）。
        """
        level = (result.level or "").strip()
        address_text = (address or "").strip()
        if not address_text or not any(keyword in address_text for keyword in self._PLACE_KEYWORDS):
            return None
        if level not in ("省", "市", "区县", "乡镇", "开发区"):
            return None
        try:
            params: dict[str, Any] = {"keywords": address_text, "offset": 10, "page": 1, "extensions": "base"}
            if city:
                params["city"] = city
                params["citylimit"] = "true"
            payload = self._get("/place/text", params)
            pois = payload.get("pois") or []
            chosen: dict[str, Any] | None = None
            for poi in pois:
                location = _clean_text(poi.get("location"))
                if location and "," in location:
                    chosen = poi
                    if _clean_text(poi.get("name")) == address_text:
                        break
            if chosen is None:
                return None
            lng_s, lat_s = str(_clean_text(chosen.get("location"))).split(",", 1)
            lng, lat = float(lng_s), float(lat_s)
            name = _clean_text(chosen.get("name")) or address_text
            parts: list[str] = []
            for part in (
                _clean_text(chosen.get("pname")),
                _clean_text(chosen.get("cityname")),
                _clean_text(chosen.get("adname")),
                _clean_text(chosen.get("address")),
                name,
            ):
                if part and part not in parts:
                    parts.append(part)
            formatted = "".join(parts) or name or address_text
            return GeocodeResult(
                longitude=lng,
                latitude=lat,
                coordinateSystem="GCJ02",
                formattedAddress=formatted,
                provider="AMAP_POI_TEXT",
                adcode=_clean_text(chosen.get("adcode")) or None,
                city=_clean_text(chosen.get("cityname")) or city,
                district=_clean_text(chosen.get("adname")) or None,
                level="兴趣点（POI 文本搜索纠偏）",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("AMap geocode 粗粒度结果经 POI 文本搜索纠偏失败，保留原结果：%s", type(exc).__name__)
            return None

    # ----------------------------------------------------------------- district
    def _query_districts(self, keywords: str, subdistrict: int, extensions: str) -> list[dict[str, Any]]:
        payload = self._get(
            "/config/district",
            {"keywords": keywords, "subdistrict": subdistrict, "extensions": extensions},
        )
        return payload.get("districts") or []

    def fetch_district(self, name: str, city: str | None = None, level: str = "DISTRICT") -> DistrictResult:
        name = (name or "").strip()
        city = (city or "").strip() or None
        if not name:
            raise AppError("REGION_NOT_FOUND", "行政区名称不能为空", status_code=404)
        wanted_level = level.lower()
        candidates: list[dict[str, Any]] = []
        city_adcode = ""
        city_citycode = ""
        city_center: tuple[float, float] | None = None

        if city:
            # 先用城市名定位，避免“南山区”等地名跨省市重名
            city_list: list[dict[str, Any]] = []
            try:
                city_list = self._query_districts(city, 1, "base")
            except AppError:
                city_list = []
            for entry in city_list:
                if _clean_text(entry.get("name")) in (city, city.rstrip("市")):
                    city_adcode = _clean_text(entry.get("adcode"))
                    city_citycode = _clean_text(entry.get("citycode"))
                    center_s = _clean_text(entry.get("center"))
                    if "," in center_s:
                        try:
                            c_lng, c_lat = center_s.split(",", 1)
                            city_center = (float(c_lng), float(c_lat))
                        except ValueError:
                            city_center = None
                    break
                children = entry.get("districts") or []
                for child in children:
                    if _clean_text(child.get("name")) in (city, city.rstrip("市")):
                        city_adcode = _clean_text(child.get("adcode"))
                        city_citycode = _clean_text(child.get("citycode"))
                        center_s = _clean_text(child.get("center"))
                        if "," in center_s:
                            try:
                                c_lng, c_lat = center_s.split(",", 1)
                                city_center = (float(c_lng), float(c_lat))
                            except ValueError:
                                city_center = None
                        break

        try:
            candidates = self._query_districts(name, 0, "all")
        except AppError:
            raise
        exact: list[dict[str, Any]] = []
        for entry in candidates:
            entry_name = _clean_text(entry.get("name"))
            entry_level = _clean_text(entry.get("level")).lower()
            if entry_name != name and entry_name != name.rstrip("市"):
                continue
            if wanted_level in ("district", "city", "province") and entry_level != wanted_level:
                continue
            exact.append(entry)
        if not exact:
            exact = [e for e in candidates if _clean_text(e.get("name")) == name and _clean_text(e.get("level")).lower() == wanted_level]

        chosen: dict[str, Any] | None = None
        if city:
            if wanted_level == "district":
                prefix = city_adcode[:4] if len(city_adcode) >= 4 else ""
                for e in exact:
                    if city_citycode and _clean_text(e.get("citycode")) == city_citycode:
                        chosen = e
                        break
                if chosen is None and prefix:
                    for e in exact:
                        if _clean_text(e.get("adcode")).startswith(prefix):
                            chosen = e
                            break
            if chosen is None and city_center is not None and exact:

                def _dist(entry: dict[str, Any]) -> float:
                    cs = _clean_text(entry.get("center"))
                    if "," not in cs:
                        return float("inf")
                    try:
                        a, b = cs.split(",", 1)
                        return (float(a) - city_center[0]) ** 2 + (float(b) - city_center[1]) ** 2
                    except ValueError:
                        return float("inf")

                nearest = min(exact, key=_dist)
                # 中心相距小于 2 度才认为属于请求城市，避免误选到同名异地
                if _dist(nearest) <= 4.0:
                    chosen = nearest
        else:
            if len(exact) == 1:
                chosen = exact[0]
            elif len(exact) > 1:
                options = [f"{_clean_text(e.get('name'))}（adcode={_clean_text(e.get('adcode'))}，中心={_clean_text(e.get('center'))}）" for e in exact]
                raise AppError(
                    "REGION_NOT_FOUND",
                    f"行政区名称“{name}”不唯一，请提供 city 或上级城市以区分",
                    {"candidates": options},
                    status_code=409,
                )
        if chosen is None:
            raise AppError(
                "REGION_NOT_FOUND",
                f"未找到行政区边界：{city or ''}{name}",
                {"name": name, "city": city, "level": level, "provider": "AMAP"},
                status_code=404,
            )
        polyline = _clean_text(chosen.get("polyline"))
        geom, warnings = _polyline_to_union(polyline)
        if geom is None:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"高德行政区“{_clean_text(chosen.get('name'))}”未返回可用的边界坐标",
                {"name": name, "adcode": _clean_text(chosen.get("adcode")), "provider": "AMAP"},
                status_code=502,
            )
        center_s = _clean_text(chosen.get("center"))
        if "," in center_s:
            c_lng_s, c_lat_s = center_s.split(",", 1)
            center_lng, center_lat = float(c_lng_s), float(c_lat_s)
        else:
            c = geom.centroid
            center_lng, center_lat = float(c.x), float(c.y)
        geojson_geom = mapping(geom)
        import json

        geojson_geom = json.loads(json.dumps(geojson_geom))
        return DistrictResult(
            name=_clean_text(chosen.get("name")) or name,
            adcode=_clean_text(chosen.get("adcode")),
            center_lng=center_lng,
            center_lat=center_lat,
            geometry=geojson_geom,
            geometry_type=geojson_geom["type"],
            level=_clean_text(chosen.get("level")) or wanted_level,
        )

    # ---------------------------------------------------------------------- POI
    def fetch_pois(
        self,
        keywords: str,
        bbox_gcj02: tuple[float, float, float, float],
        *,
        dataset_type: str = "POI",
        max_pages: int = 10,
    ) -> UnifiedDataset:
        """按 GCJ-02 矩形 bbox 做多边形检索。bbox = (minLng, minLat, maxLng, maxLat)。"""
        min_lng, min_lat, max_lng, max_lat = (float(v) for v in bbox_gcj02)
        polygon = f"{min_lng:.6f},{min_lat:.6f}|{max_lng:.6f},{min_lat:.6f}|{max_lng:.6f},{max_lat:.6f}|{min_lng:.6f},{max_lat:.6f}"
        features: list[dict[str, Any]] = []
        total_count = 0
        pages_requested = 0
        max_pages = max(1, int(max_pages))
        for page in range(1, max_pages + 1):
            pages_requested = page
            payload = self._get(
                "/place/polygon",
                {
                    "polygon": polygon,
                    "keywords": keywords,
                    "offset": 25,
                    "page": page,
                    "extensions": "base",
                },
            )
            try:
                total_count = int(payload.get("count") or 0)
            except (TypeError, ValueError):
                total_count = 0
            pois = payload.get("pois") or []
            if not pois:
                break
            for poi in pois:
                location = _clean_text(poi.get("location"))
                if "," not in location:
                    continue
                try:
                    lng_s, lat_s = location.split(",", 1)
                    lng, lat = float(lng_s), float(lat_s)
                except ValueError:
                    continue
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [lng, lat]},
                        "properties": {
                            "poiId": _clean_text(poi.get("id")) or None,
                            "name": _clean_text(poi.get("name")),
                            "address": _clean_text(poi.get("address")),
                            "type": _clean_text(poi.get("type")),
                            "typecode": _clean_text(poi.get("typecode")),
                            "adname": _clean_text(poi.get("adname")),
                            "cityname": _clean_text(poi.get("cityname")),
                            "pname": _clean_text(poi.get("pname")),
                        },
                    }
                )
            if len(pois) < 25 or total_count <= pages_requested * 25:
                break
        truncated = bool(total_count > len(features)) and pages_requested >= max_pages
        warnings: list[str] = []
        quality = "GOOD"
        if not features:
            quality = "INSUFFICIENT"
            warnings.append(f"高德 POI 检索（{keywords}）未返回结果")
        elif truncated:
            quality = "DEGRADED"
            warnings.append(f"高德 POI 检索（{keywords}）达到分页上限 {max_pages} 页：返回 {len(features)} / 接口报告 {total_count} 条，结果可能不完整")
        fetched_at = utc_now_iso()
        completeness = "COMPLETE" if features and not truncated else ("PARTIAL" if truncated else "NO_DATA")
        provenance = build_provenance(
            data_source="AMAP",
            retrieval_method="AMAP_POLYGON_SEARCH",
            retrieval_status="SUCCESS",
            fetched_at=fetched_at,
            completeness=completeness,
            degradation_reason=("；".join(warnings) if warnings else None),
        )
        return UnifiedDataset(
            dataset_id=make_dataset_id("AMAP", dataset_type),
            dataset_type=dataset_type,
            provider="AMAP",
            data_mode="REAL",
            source_crs="GCJ02",
            source_coordinate_system="GCJ02",
            internal_crs="GCJ02",
            transformation_applied=[],
            feature_count=len(features),
            quality_status=quality,
            warnings=warnings,
            license_metadata={
                "name": "高德地图开放平台服务条款",
                "attribution": "高德地图",
                "note": "高德数据为 GCJ-02；缓存、落盘、展示、再分发须遵守高德开放平台条款，本应用仅在任务内存中保留必要数据",
            },
            raw_reference=f"{self.base_url}/place/polygon?keywords={keywords}&page=1..{pages_requested}",
            geojson={"type": "FeatureCollection", "features": features},
            meta={
                "keywords": keywords,
                "apiTotalCount": total_count,
                "pagesRequested": pages_requested,
                "maxPages": max_pages,
                "truncated": truncated,
                "queryPolygonGcj02": polygon,
                "provenance": provenance,
            },
        )

    # ------------------------------------------------------- realtime traffic
    def fetch_traffic_snapshot(
        self,
        bbox_gcj02: tuple[float, float, float, float],
        *,
        extensions: str = "all",
    ) -> dict[str, Any]:
        """高德交通态势矩形查询（GCJ-02 口径）；返回归一化快照，坐标为 GCJ-02。

        注意：这是机动车路况（畅通/缓行/拥堵/严重拥堵），不是步行人流/人行道实测；
        上层转换到 WGS84 并映射到步行边后必须显式披露该口径。结果按 bbox+extensions TTL 缓存。
        """
        min_lng, min_lat, max_lng, max_lat = (float(v) for v in bbox_gcj02)
        if not (min_lng < max_lng and min_lat < max_lat):
            raise AppError("DATA_PROVIDER_ERROR", "高德交通态势查询 bbox 非法", {"bbox": list(bbox_gcj02)}, status_code=400)
        cache_key = f"{min_lng:.4f},{min_lat:.4f},{max_lng:.4f},{max_lat:.4f}|{extensions}"
        now = time.monotonic()
        if self.traffic_cache_ttl_seconds > 0:
            with self._traffic_cache_lock:
                cached = self._traffic_cache.get(cache_key)
                if cached is not None and now - cached[0] <= self.traffic_cache_ttl_seconds:
                    self._traffic_cache.move_to_end(cache_key)
                    return copy.deepcopy(cached[1])
        rectangle = f"{min_lng:.6f},{min_lat:.6f};{max_lng:.6f},{max_lat:.6f}"
        warnings: list[str] = []
        try:
            payload = self._get(AMAP_TRAFFIC_RECTANGLE_PATH, {"rectangle": rectangle, "extensions": extensions, "output": "json"})
        except AppError as exc:
            if str((exc.details or {}).get("infocode") or "") == "20003":
                # 高德交通态势仅在部分城市/道路有覆盖，未覆盖区域返回 20003：按无数据处理而不是异常
                snapshot: dict[str, Any] = {
                    "provider": "AMAP",
                    "dataMode": "REALTIME_TRAFFIC",
                    "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
                    "available": False,
                    "status": "NO_DATA",
                    "coordinateSystem": "GCJ02",
                    "observedAt": utc_now_iso(),
                    "bbox": [min_lng, min_lat, max_lng, max_lat],
                    "description": None,
                    "evaluation": {},
                    "roadCount": 0,
                    "segmentCount": 0,
                    "roads": [],
                    "warnings": ["高德交通态势在该区域无覆盖或暂无路况数据（infocode=20003）"],
                    "note": "高德交通态势为机动车路况（畅通/缓行/拥堵/严重拥堵），映射到步行边仅作拥挤代理，不代表步行人流或人行道实测",
                }
                return snapshot
            raise
        info = payload.get("trafficinfo") if isinstance(payload, dict) else None
        info = info if isinstance(info, dict) else {}
        raw_roads = info.get("roads") if isinstance(info.get("roads"), list) else []
        roads: list[dict[str, Any]] = []
        for road in raw_roads:
            if not isinstance(road, dict):
                continue
            points = _traffic_polyline(road.get("polyline"))
            if len(points) < 2:
                continue
            try:
                speed = float(road.get("speed")) if road.get("speed") not in (None, "", []) else None
            except (TypeError, ValueError):
                speed = None
            status_text = _traffic_status_text(road.get("status"))
            roads.append(
                {
                    "name": _clean_text(road.get("name")) or None,
                    "status": _traffic_status_code(road.get("status")),
                    "statusText": status_text or None,
                    "direction": _clean_text(road.get("direction")) or None,
                    "speedKmh": speed if speed is not None and math.isfinite(speed) else None,
                    "lcodes": _clean_text(road.get("lcodes")) or None,
                    "polyline": points,
                }
            )
        warnings: list[str] = []
        if not raw_roads:
            warnings.append("高德交通态势未返回任何道路路况（可能超出实时路况覆盖范围）")
        elif not roads:
            warnings.append(f"高德交通态势返回 {len(raw_roads)} 条道路但均缺少有效折线几何，无法匹配步行边")
        snapshot: dict[str, Any] = {
            "provider": "AMAP",
            "dataMode": "REALTIME_TRAFFIC",
            "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
            "available": bool(roads),
            "status": "AVAILABLE" if roads else "NO_DATA",
            "coordinateSystem": "GCJ02",
            "observedAt": utc_now_iso(),
            "bbox": [min_lng, min_lat, max_lng, max_lat],
            "description": _clean_text(info.get("description")) or None,
            "evaluation": info.get("evaluation") if isinstance(info.get("evaluation"), dict) else {},
            "roadCount": len(raw_roads),
            "segmentCount": len(roads),
            "roads": roads,
            "warnings": warnings,
            "note": "高德交通态势为机动车路况（畅通/缓行/拥堵/严重拥堵），映射到步行边仅作拥挤代理，不代表步行人流或人行道实测",
        }
        if self.traffic_cache_ttl_seconds > 0 and roads:
            with self._traffic_cache_lock:
                self._traffic_cache[cache_key] = (now, copy.deepcopy(snapshot))
                self._traffic_cache.move_to_end(cache_key)
                while len(self._traffic_cache) > _TRAFFIC_CACHE_MAX_ENTRIES:
                    self._traffic_cache.popitem(last=False)
        return snapshot
