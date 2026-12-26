"""OSM Provider：不再依赖本地 PBF 文件，所有区域均实时从 Overpass API 拉取真实道路/水系/桥隧（OSM API 0.6 仅作备用）。

默认公开 Overpass 镜像 overpass.openstreetmap.fr 可实时查询任意区域；
原始 OSM 坐标为 WGS84，结果按 bbox 缓存：进程内短期 TTL + 可选磁盘缓存（默认开启，重启/多实例复用，仍遵守 ODbL 署名要求）。
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from app.core.config import BACKEND_DIR, Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.domain.events import utc_now_iso
from app.domain.provenance import OSM_API_MAP_FALLBACK, OSM_LIVE_UNAVAILABLE, OSM_OVERPASS_LIVE, build_provenance
from app.providers.osm.disk_cache import OsmDiskCache
from app.spatial.geometry.multipolygon import assemble_water_relation

logger = logging.getLogger(__name__)

OSM_LICENSE = {
    "name": "ODbL 1.0",
    "attribution": "© OpenStreetMap contributors",
    "url": "https://www.openstreetmap.org/copyright",
    "note": "OSM 数据在 ODbL 许可下使用；展示需署名 OpenStreetMap contributors",
}


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    # numpy 标量
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = value.item()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(value, (list, tuple, set)):
        return ",".join(str(v) for v in value)
    if isinstance(value, (str, int, float, bool)):
        return value
    try:
        if value != value:  # NaN/NA
            return None
    except Exception:  # noqa: BLE001
        pass
    return str(value)


def _clean_props(row: Any, keys: list[str]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for key in keys:
        try:
            value = row.get(key)
        except Exception:  # noqa: BLE001
            value = None
        cleaned = _clean(value)
        if cleaned is not None and cleaned != "":
            props[key] = cleaned
    return props


def _gdf_to_features(gdf: Any, keys: list[str], *, kind: str | None = None) -> list[dict[str, Any]]:
    from shapely.geometry import mapping

    features: list[dict[str, Any]] = []
    if gdf is None or len(gdf) == 0:
        return features
    for _, row in gdf.iterrows():
        geom = row.get("geometry")
        if geom is None or geom.is_empty:
            continue
        try:
            geom_json = mapping(geom)
        except Exception:  # noqa: BLE001
            continue
        props = _clean_props(row, keys)
        if kind is not None:
            props["kind"] = kind
        features.append(
            {
                "type": "Feature",
                "geometry": geom_json,
                "properties": props,
            }
        )
    return features


class OsmProvider:
    name = "OSM"

    def __init__(self, settings: Settings) -> None:
        self.enabled = settings.osm_enabled
        self.online_enabled = bool(getattr(settings, "osm_online_fallback_enabled", True))
        self.online_api_url = str(getattr(settings, "osm_online_api_url", "https://api.openstreetmap.org/api/0.6/map"))
        self.online_timeout = float(getattr(settings, "osm_online_timeout_seconds", 30.0))
        self.online_max_attempts = max(1, int(getattr(settings, "osm_online_max_attempts", 3)))
        self.online_failure_cooldown = max(0.0, float(getattr(settings, "osm_online_failure_cooldown_seconds", 300.0)))
        self._online_cooldown_until = 0.0
        self.overpass_enabled = bool(getattr(settings, "osm_overpass_enabled", True))
        self.overpass_api_url = str(getattr(settings, "osm_overpass_api_url", "https://overpass.openstreetmap.fr/api/interpreter"))
        self.overpass_timeout = float(getattr(settings, "osm_overpass_timeout_seconds", 25.0))
        self.overpass_max_attempts = max(1, int(getattr(settings, "osm_overpass_max_attempts", 2)))
        self.online_max_bbox_area = float(getattr(settings, "osm_online_max_bbox_area_degrees", 0.2))
        self.cache_ttl_seconds = max(0.0, float(getattr(settings, "osm_cache_ttl_seconds", 900.0)))
        self.cache_max_entries = max(1, int(getattr(settings, "osm_cache_max_entries", 32)))
        self._online_cache: dict[tuple[float, float, float, float], tuple[float, dict[str, UnifiedDataset]]] = {}
        self._lock = threading.Lock()
        self.disk_cache: OsmDiskCache | None = None
        if bool(getattr(settings, "osm_disk_cache_enabled", True)) and self.cache_ttl_seconds > 0:
            raw_dir = str(getattr(settings, "osm_disk_cache_dir", "") or "").strip()
            cache_dir = Path(raw_dir) if raw_dir else BACKEND_DIR / "data" / "cache" / "osm"
            try:
                self.disk_cache = OsmDiskCache(cache_dir, ttl_seconds=self.cache_ttl_seconds, max_entries=self.cache_max_entries)
            except OSError as exc:
                logger.warning("OSM 磁盘缓存初始化失败，仅使用内存缓存：%s", exc)
                self.disk_cache = None

    def available(self) -> bool:
        return bool(self.enabled and self.online_enabled)

    def _ensure_available(self) -> None:
        if not self.enabled:
            raise AppError("DATA_PROVIDER_ERROR", "OSM 数据源已禁用（OSM_ENABLED=false）", {"provider": "OSM"}, 503)
        if not self.online_enabled:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                "OSM 实时在线数据源已禁用（OSM_ONLINE_FALLBACK_ENABLED=false）；本版本不再读取本地 PBF",
                {"provider": "OSM"},
                503,
            )

    def _memory_put(self, cache_key: tuple[float, float, float, float], result: dict[str, UnifiedDataset]) -> None:
        now = time.monotonic()
        with self._lock:
            self._online_cache.pop(cache_key, None)
            self._online_cache[cache_key] = (now, result)
            while len(self._online_cache) > self.cache_max_entries:
                oldest = next(iter(self._online_cache))
                self._online_cache.pop(oldest, None)

    def _cache_get(self, cache_key: tuple[float, float, float, float]) -> dict[str, UnifiedDataset] | None:
        if self.cache_ttl_seconds <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            cached = self._online_cache.get(cache_key)
            if cached is not None:
                stored_at, result = cached
                if now - stored_at <= self.cache_ttl_seconds:
                    return result
                self._online_cache.pop(cache_key, None)
        # 进程内未命中时回退到磁盘缓存（跨重启/多实例复用同一 bbox 的 Overpass 响应）
        if self.disk_cache is not None:
            restored = self.disk_cache.get(cache_key)
            if restored is not None:
                self._memory_put(cache_key, restored)
                return restored
        return None

    def _cache_set(self, cache_key: tuple[float, float, float, float], result: dict[str, UnifiedDataset]) -> None:
        if self.cache_ttl_seconds <= 0:
            return
        self._memory_put(cache_key, result)
        if self.disk_cache is not None:
            self.disk_cache.set(cache_key, result)

    def fetch_bundle(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]:
        """实时拉取真实 OSM 道路/水系/桥隧（Overpass 优先，OSM API 0.6 备用；不读取本地 PBF）。"""
        self._ensure_available()
        bbox = [float(v) for v in bbox_wgs84]
        if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
            raise AppError("DATA_PROVIDER_ERROR", "OSM 查询 bbox 非法", {"bbox": bbox}, 400)
        errors: list[str] = []
        if self.overpass_enabled:
            try:
                live = self._fetch_overpass_bundle(tuple(bbox))
                if live["roads"].feature_count > 0:
                    logger.info("OSM Overpass 实时拉取成功 bbox=%s roads=%s", bbox, live["roads"].feature_count)
                    return live
                logger.warning("OSM Overpass 实时查询未返回道路 bbox=%s", bbox)
                errors.append("Overpass 未返回道路")
            except Exception as exc:  # noqa: BLE001
                logger.warning("OSM Overpass 实时拉取失败 bbox=%s：%s: %s", bbox, type(exc).__name__, exc)
                errors.append(f"Overpass: {type(exc).__name__}")
        try:
            online = self._fetch_online_bundle(tuple(bbox))
            if online["roads"].feature_count > 0:
                logger.info("OSM API 实时备用成功 bbox=%s roads=%s", bbox, online["roads"].feature_count)
                return online
            logger.warning("OSM API 实时备用未返回道路 bbox=%s", bbox)
            errors.append("OSM API 未返回道路")
        except Exception as exc:  # noqa: BLE001
            logger.warning("OSM API 实时备用失败 bbox=%s：%s: %s", bbox, type(exc).__name__, exc)
            errors.append(f"OSM API: {type(exc).__name__}")
            if self.online_failure_cooldown > 0:
                self._online_cooldown_until = time.monotonic() + self.online_failure_cooldown
        # 实时源全部失败/为空：返回空数据集（由 MapDataService 显式道路缺失降级并披露，不静默 MOCK）
        reason = "；".join(errors) or "实时 OSM 数据源未返回道路"
        retrieval = "OSM 实时数据源（Overpass / OSM API 0.6）；未使用本地 PBF"
        fetched_at = utc_now_iso()
        unavailable_prov = build_provenance(
            data_source="OSM", retrieval_method=OSM_LIVE_UNAVAILABLE, retrieval_status="UNAVAILABLE",
            fetched_at=fetched_at, completeness="UNAVAILABLE", degradation_reason=reason,
        )
        return {
            "roads": self._dataset(
                dataset_type="ROAD",
                features=[],
                empty_warning=f"OSM 实时拉取未返回道路：{reason}",
                empty_quality="INSUFFICIENT",
                extra={"networkType": "all-road-highway", "retrievalMethod": OSM_LIVE_UNAVAILABLE, "provenance": unavailable_prov},
                raw_reference=retrieval,
            ),
            "waterways": self._dataset(
                dataset_type="WATERWAY",
                features=[],
                empty_warning="OSM 实时拉取未返回水系数据（实时源失败或区域内无水体）",
                empty_quality="INSUFFICIENT",
                extra={"retrievalMethod": OSM_LIVE_UNAVAILABLE, "provenance": unavailable_prov, "waterCompleteness": "UNAVAILABLE", "waterIssues": ["OSM 实时数据源不可用"]},
                raw_reference=retrieval,
            ),
            "bridges": self._dataset(
                dataset_type="BRIDGE_TUNNEL",
                features=[],
                empty_warning="OSM 实时拉取未返回 bridge/tunnel 标签",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_LIVE_UNAVAILABLE, "provenance": unavailable_prov},
                raw_reference=retrieval,
            ),
            "barriers": self._dataset(
                dataset_type="WALKING_BARRIER",
                features=[],
                empty_warning="OSM 实时拉取未返回 railway/barrier 线性障碍",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_LIVE_UNAVAILABLE, "provenance": unavailable_prov},
                raw_reference=retrieval,
            ),
        }

    # ------------------------------------------------------- facility realtime fallback
    def fetch_facilities(
        self,
        bbox_wgs84: tuple[float, float, float, float],
        *,
        osm_key: str = "amenity",
        osm_value: str = "pharmacy",
        dataset_type: str = "PHARMACY_POI",
        facility_label: str = "药店",
    ) -> UnifiedDataset:
        """OSM Overpass 备用真实设施数据源（行业配置 ``osmFallback`` 驱动；无结果/失败时由上层显式切换）。

        - 查询 ``[osm_key=osm_value]`` 的 node/way/relation（way/relation 取 ``out center`` 中心点）；
        - 失败抛 AppError（由调用方记录并继续抛出原始可行动失败，不降级为模拟数据）；
        - 返回数据集 ``dataset_type``（默认 PHARMACY_POI），meta 标注 ``retrievalMethod=OSM_OVERPASS_<TYPE>``。
        """
        if not self.enabled:
            raise AppError("DATA_PROVIDER_ERROR", "OSM 数据源已禁用（OSM_ENABLED=false）", {"provider": "OSM"}, 503)
        if not self.overpass_enabled:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                "OSM Overpass 已禁用（OSM_OVERPASS_ENABLED=false），无法使用设施备用源",
                {"provider": "OSM_OVERPASS"},
                503,
            )
        if not re.fullmatch(r"[A-Za-z0-9_:]+", str(osm_key)) or not re.fullmatch(r"[A-Za-z0-9_:.\- ]+", str(osm_value)):
            raise AppError("DATA_PROVIDER_ERROR", "OSM 备用查询标签非法", {"osmKey": osm_key, "osmValue": osm_value}, 400)
        import requests

        min_lon, min_lat, max_lon, max_lat = (float(v) for v in bbox_wgs84)
        if not (min_lon < max_lon and min_lat < max_lat):
            raise AppError("DATA_PROVIDER_ERROR", "OSM 备用设施查询 bbox 非法", {"bbox": list(bbox_wgs84)}, 400)
        area_deg2 = (max_lon - min_lon) * (max_lat - min_lat)
        if area_deg2 > self.online_max_bbox_area:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"分析区域 bbox 过大（{area_deg2:.4f} 平方度），超出 Overpass 备用设施查询限制 {self.online_max_bbox_area} 平方度",
                {"provider": "OSM_OVERPASS", "areaDegrees2": area_deg2, "maxAreaDegrees2": self.online_max_bbox_area},
                status_code=422,
            )
        retrieval_method = "OSM_OVERPASS_" + (str(dataset_type or "FACILITY").replace("_POI", "") or "FACILITY")
        query = (
            f"[out:json][timeout:{max(5, int(self.overpass_timeout))}];\n"
            "(\n"
            f'  nwr["{osm_key}"="{osm_value}"]({min_lat},{min_lon},{max_lat},{max_lon});\n'
            ");\n"
            "out center;\n"
        )
        payload: dict[str, Any] | None = None
        last_error: Exception | None = None
        for attempt in range(1, self.overpass_max_attempts + 1):
            try:
                response = requests.post(
                    self.overpass_api_url,
                    data={"data": query},
                    timeout=self.overpass_timeout,
                    headers={"User-Agent": "CityDomainBrain/3.0 (OSM Overpass facility fallback)"},
                )
                if response.status_code != 200:
                    raise AppError(
                        "DATA_PROVIDER_ERROR",
                        f"Overpass API HTTP {response.status_code}",
                        {"provider": "OSM_OVERPASS", "status": response.status_code, "url": self.overpass_api_url},
                        503,
                    )
                payload = response.json()
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning("OSM 备用设施查询失败 attempt=%s/%s：%s: %s", attempt, self.overpass_max_attempts, type(exc).__name__, exc)
                if attempt < self.overpass_max_attempts:
                    time.sleep(min(2.0, 0.5 * attempt))
        if payload is None:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"Overpass 备用设施查询失败（已重试 {self.overpass_max_attempts} 次）：{type(last_error).__name__}: {last_error}",
                {"provider": "OSM_OVERPASS", "url": self.overpass_api_url},
                status_code=503,
            ) from last_error
        elements = payload.get("elements") if isinstance(payload, dict) else None
        if not isinstance(elements, list):
            elements = []
        features: list[dict[str, Any]] = []
        seen: set[tuple[float, float]] = set()
        for element in elements:
            if not isinstance(element, dict):
                continue
            tags = element.get("tags") or {}
            lat = element.get("lat")
            lon = element.get("lon")
            if lat is None or lon is None:
                center = element.get("center") or {}
                if isinstance(center, dict):
                    lat, lon = center.get("lat"), center.get("lon")
            try:
                lat_f, lon_f = float(lat), float(lon)
            except (TypeError, ValueError):
                continue
            if not (-180 <= lon_f <= 180 and -90 <= lat_f <= 90):
                continue
            key = (round(lon_f, 6), round(lat_f, 6))
            if key in seen:
                continue
            seen.add(key)
            name = str(tags.get("name") or "").strip() or f"未命名{facility_label}"
            street = " ".join(
                part
                for part in (str(tags.get("addr:street") or "").strip(), str(tags.get("addr:housenumber") or "").strip())
                if part
            )
            address = " ".join(part for part in (str(tags.get("addr:city") or "").strip(), street) if part).strip() or None
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(lon_f, 6), round(lat_f, 6)]},
                    "properties": {
                        "name": name,
                        "address": address,
                        "facilityLabel": facility_label,
                        "osmKey": osm_key,
                        "osmValue": osm_value,
                        "osmType": element.get("type"),
                        "osmId": element.get("id"),
                        "source": retrieval_method,
                    },
                }
            )
        fetched_at = utc_now_iso()
        provenance = build_provenance(
            data_source="OSM",
            retrieval_method=retrieval_method,
            retrieval_status="AVAILABLE" if features else "EMPTY",
            fetched_at=fetched_at,
            completeness="UNKNOWN" if features else "UNAVAILABLE",
            degradation_reason=None if features else f"Overpass 未返回区域内 {osm_key}={osm_value} 要素",
        )
        return self._dataset(
            dataset_type=dataset_type,
            features=features,
            empty_warning=f"OSM Overpass 备用查询未返回区域内{facility_label}（{osm_key}={osm_value}）",
            empty_quality="INSUFFICIENT",
            extra={
                "retrievalMethod": retrieval_method,
                "provenance": provenance,
                "facilityLabel": facility_label,
                "osmQuery": {osm_key: osm_value},
                "bbox": [min_lon, min_lat, max_lon, max_lat],
                "sampleNote": f"OSM {facility_label} POI 来自开放街图志愿者贡献，覆盖完整性与高德 POI 不同",
            },
            raw_reference=f"OSM Overpass 实时查询（nwr[{osm_key}={osm_value}] out center）",
        )

    def fetch_pharmacies(self, bbox_wgs84: tuple[float, float, float, float]) -> UnifiedDataset:
        """向后兼容入口：等价于 fetch_facilities(amenity=pharmacy, dataset_type=PHARMACY_POI)。"""
        return self.fetch_facilities(
            bbox_wgs84,
            osm_key="amenity",
            osm_value="pharmacy",
            dataset_type="PHARMACY_POI",
            facility_label="药店",
        )

    # ------------------------------------------------------- Overpass realtime fallback
    def _fetch_overpass_bundle(self, bbox: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]:
        """OSM 实时 Overpass API 查询：实时拉取真实道路/水系/桥隧（水系含 way 与 multipolygon relation）。"""
        import requests
        from shapely.geometry import mapping, shape
        from shapely.ops import transform as shapely_transform
        from shapely.validation import make_valid

        min_lon, min_lat, max_lon, max_lat = (float(v) for v in bbox)
        if not (min_lon < max_lon and min_lat < max_lat):
            raise AppError("DATA_PROVIDER_ERROR", "Overpass 查询 bbox 非法", {"bbox": list(bbox)}, 400)
        area_deg2 = (max_lon - min_lon) * (max_lat - min_lat)
        if area_deg2 > self.online_max_bbox_area:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"分析区域 bbox 过大（{area_deg2:.4f} 平方度），超出 Overpass 实时查询限制 {self.online_max_bbox_area} 平方度；请缩小分析范围",
                {"provider": "OSM_OVERPASS", "areaDegrees2": area_deg2, "maxAreaDegrees2": self.online_max_bbox_area},
                status_code=422,
            )
        cache_key = (min_lon, min_lat, max_lon, max_lat)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        query = (
            f"[out:json][timeout:{max(5, int(self.overpass_timeout))}];\n"
            "(\n"
            f"  way[\"highway\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"natural\"=\"water\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"landuse\"=\"reservoir\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"waterway\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"bridge\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"tunnel\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"railway\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  way[\"barrier\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  node[\"highway\"=\"crossing\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  relation[\"natural\"=\"water\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            f"  relation[\"landuse\"=\"reservoir\"]({min_lat},{min_lon},{max_lat},{max_lon});\n"
            ");\n"
            "out geom;\n"
        )
        payload: dict[str, Any] | None = None
        last_error: Exception | None = None
        for attempt in range(1, self.overpass_max_attempts + 1):
            try:
                response = requests.post(
                    self.overpass_api_url,
                    data={"data": query},
                    timeout=self.overpass_timeout,
                    headers={"User-Agent": "CityDomainBrain/3.0 (OSM Overpass realtime fallback)"},
                )
                if response.status_code != 200:
                    raise AppError(
                        "DATA_PROVIDER_ERROR",
                        f"Overpass API HTTP {response.status_code}",
                        {"provider": "OSM_OVERPASS", "status": response.status_code, "url": self.overpass_api_url},
                        503,
                    )
                payload = response.json()
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning("OSM Overpass 实时请求失败 attempt=%s/%s：%s: %s", attempt, self.overpass_max_attempts, type(exc).__name__, exc)
                if attempt < self.overpass_max_attempts:
                    time.sleep(min(2.0, 0.5 * attempt))
        if payload is None:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"Overpass API 实时查询失败（已重试 {self.overpass_max_attempts} 次）：{type(last_error).__name__}: {last_error}",
                {"provider": "OSM_OVERPASS", "url": self.overpass_api_url},
                status_code=503,
            ) from last_error
        roads_features: list[dict[str, Any]] = []
        water_features: list[dict[str, Any]] = []
        bridge_features: list[dict[str, Any]] = []
        barrier_features: list[dict[str, Any]] = []
        crossing_features: list[dict[str, Any]] = []
        fetched_at = utc_now_iso()
        water_issues: list[str] = []
        water_relation_count = 0
        parsed_relation_count = 0
        raw_remark = payload.get("remark")
        if raw_remark:
            water_issues.append(f"overpass_remark:{str(raw_remark)[:200]}")
        elements = payload.get("elements")
        if not isinstance(elements, list):
            elements = []
            water_issues.append("overpass_elements_missing")
        for element in elements:
            if not isinstance(element, dict):
                continue
            element_type = element.get("type")
            tags = element.get("tags") or {}
            if element_type == "relation":
                natural = str(tags.get("natural") or "").lower()
                landuse = str(tags.get("landuse") or "").lower()
                if natural != "water" and landuse != "reservoir":
                    continue
                water_relation_count += 1
                relation_id = element.get("id")
                geometry_obj, issues = assemble_water_relation(element.get("members"))
                for issue in issues:
                    water_issues.append(f"relation[{relation_id}]:{issue}")
                if geometry_obj is None or geometry_obj.is_empty:
                    continue
                water_features.append(
                    {
                        "type": "Feature",
                        "geometry": mapping(geometry_obj),
                        "properties": {
                            "name": tags.get("name"),
                            "natural": tags.get("natural"),
                            "water": tags.get("water"),
                            "landuse": tags.get("landuse"),
                            "kind": "water_area",
                            "osmType": "relation",
                            "osmId": relation_id,
                        },
                    }
                )
                parsed_relation_count += 1
                continue
            if element_type == "node":
                crossing_tag = tags.get("crossing")
                if str(tags.get("highway") or "").strip().lower() != "crossing" and crossing_tag is None:
                    continue
                try:
                    node_lat, node_lon = float(element.get("lat")), float(element.get("lon"))
                except (TypeError, ValueError):
                    continue
                crossing_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [node_lon, node_lat]},
                        "properties": {
                            **{
                                key: tags.get(key)
                                for key in ("crossing", "crossing:signal", "traffic_signals", "tactile_paving", "wheelchair", "foot", "name")
                                if tags.get(key) is not None
                            },
                            "highway": "crossing",
                            "kind": "walking_crossing",
                            "osmType": "node",
                            "osmId": element.get("id"),
                        },
                    }
                )
                continue
            if element_type != "way":
                continue
            coordinates: list[list[float]] = []
            for point in element.get("geometry") or []:
                try:
                    lon = float(point["lon"])
                    lat = float(point["lat"])
                except (KeyError, TypeError, ValueError):
                    continue
                coordinates.append([lon, lat])
            if len(coordinates) < 2:
                if str(tags.get("natural") or "").lower() == "water" or str(tags.get("landuse") or "").lower() == "reservoir" or "waterway" in tags:
                    water_issues.append(f"way[{element.get('id')}]:missing_geometry")
                continue
            if "highway" in tags:
                roads_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": coordinates},
                        "properties": {
                            k: tags.get(k)
                            for k in (
                                "name", "highway", "oneway", "lanes", "foot", "access", "sidewalk",
                                "motor_vehicle", "vehicle", "bridge", "tunnel", "layer", "surface",
                                "service", "junction", "ford", "crossing",
                            )
                            if tags.get(k) is not None
                        },
                    }
                )
            if "railway" in tags or "barrier" in tags:
                barrier_kind = "railway" if "railway" in tags else "barrier"
                barrier_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": coordinates},
                        "properties": {
                            "kind": barrier_kind,
                            **{
                                key: tags.get(key)
                                for key in ("railway", "barrier", "bridge", "tunnel", "layer", "name")
                                if tags.get(key) is not None
                            },
                        },
                    }
                )
            natural = str(tags.get("natural") or "").lower()
            landuse = str(tags.get("landuse") or "").lower()
            if natural == "water" or landuse == "reservoir":
                closed = len(coordinates) >= 4 and coordinates[0] == coordinates[-1]
                if closed:
                    raw_geometry = {"type": "Polygon", "coordinates": [coordinates]}
                    try:
                        poly = shape(raw_geometry)
                        if not poly.is_valid:
                            repaired = make_valid(poly)
                            if repaired.geom_type in ("Polygon", "MultiPolygon") and not repaired.is_empty:
                                water_issues.append(f"way[{element.get('id')}]:invalid_water_area_repaired")
                                raw_geometry = mapping(repaired)
                            else:
                                water_issues.append(f"way[{element.get('id')}]:invalid_water_area")
                                raw_geometry = {"type": "LineString", "coordinates": coordinates}
                        else:
                            raw_geometry = mapping(poly)
                    except Exception:  # noqa: BLE001
                        water_issues.append(f"way[{element.get('id')}]:invalid_water_area")
                        raw_geometry = {"type": "LineString", "coordinates": coordinates}
                else:
                    water_issues.append(f"way[{element.get('id')}]:water_area_not_closed")
                    raw_geometry = {"type": "LineString", "coordinates": coordinates}
                water_features.append(
                    {
                        "type": "Feature",
                        "geometry": raw_geometry,
                        "properties": {
                            "name": tags.get("name"),
                            "natural": tags.get("natural"),
                            "water": tags.get("water"),
                            "landuse": tags.get("landuse"),
                            "kind": "water_area",
                            "osmType": "way",
                            "osmId": element.get("id"),
                        },
                    }
                )
            if "waterway" in tags:
                water_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": coordinates},
                        "properties": {"name": tags.get("name"), "waterway": tags.get("waterway"), "kind": "waterway", "osmType": "way", "osmId": element.get("id")},
                    }
                )
            bridge = tags.get("bridge") not in (None, "no")
            tunnel = tags.get("tunnel") not in (None, "no")
            if bridge or tunnel:
                bridge_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": coordinates},
                        "properties": {
                            "name": tags.get("name"),
                            "highway": tags.get("highway"),
                            "bridge": tags.get("bridge"),
                            "tunnel": tags.get("tunnel"),
                            "layer": tags.get("layer"),
                            "kind": "bridge" if bridge else "tunnel",
                        },
                    }
                )
        # 去重：同一水体可能既有 way 又被 relation 的 outer 引用；按归一化几何去重，避免重复计数。
        deduped_water: list[dict[str, Any]] = []
        seen_water_geometry: set[bytes] = set()
        deduped_count = 0
        for feature in water_features:
            if (feature.get("properties") or {}).get("kind") == "water_area":
                try:
                    # 坐标在 JSON 浮点表示中可能有 1e-16 级差异；统一到 1e-7 度（约 1cm）后比较归一化几何。
                    canonical = shapely_transform(lambda x, y: (round(x, 7), round(y, 7)), shape(feature["geometry"]))
                    geometry_key = canonical.normalize().wkb
                except Exception:  # noqa: BLE001
                    geometry_key = None
                if geometry_key is not None:
                    if geometry_key in seen_water_geometry:
                        deduped_count += 1
                        continue
                    seen_water_geometry.add(geometry_key)
            deduped_water.append(feature)
        water_features = deduped_water
        if water_issues:
            water_completeness = "PARTIAL"
        elif not water_features:
            water_completeness = "NO_WATER_DATA"
        else:
            water_completeness = "COMPLETE"
        if water_relation_count > parsed_relation_count:
            water_issues.append("overpass_water_relation_not_parsed")
            water_completeness = "PARTIAL"
        water_warning = ""
        if water_completeness != "COMPLETE":
            water_warning = (
                f"OSM 水系数据不完整（{water_completeness}，issues={len(water_issues)}）："
                + "；".join(water_issues[:6])
                + "。候选点需结合高德公园/湖泊 POI 近似排除并实地核查，不能把近似范围当作精确湖泊边界。"
            )
        retrieval = f"Overpass API 实时查询（{self.overpass_api_url}；bbox={min_lon},{min_lat},{max_lon},{max_lat}）"
        road_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_OVERPASS_LIVE, fetched_at=fetched_at,
            completeness="COMPLETE" if roads_features else "NO_DATA",
            degradation_reason=None if roads_features else "Overpass 实时查询未返回道路",
        )
        water_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_OVERPASS_LIVE, fetched_at=fetched_at,
            completeness=water_completeness, degradation_reason=water_warning or None,
            extra={"relationCount": water_relation_count, "parsedRelationCount": parsed_relation_count, "issues": water_issues},
        )
        bridge_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_OVERPASS_LIVE, fetched_at=fetched_at,
            completeness="COMPLETE" if bridge_features else "NO_DATA",
            degradation_reason=None if bridge_features else "Overpass 实时查询未发现 bridge/tunnel 标签",
        )
        water_dataset = self._dataset(
            dataset_type="WATERWAY",
            features=water_features,
            empty_warning="Overpass 实时查询未返回区域内水系数据（可能无水体或数据缺失）",
            empty_quality="INSUFFICIENT",
            extra={
                "retrievalMethod": OSM_OVERPASS_LIVE,
                "bbox": [min_lon, min_lat, max_lon, max_lat],
                "provenance": water_provenance,
                "waterCompleteness": water_completeness,
                "waterIssues": water_issues,
                "waterRelationCount": water_relation_count,
                "waterParsedRelationCount": parsed_relation_count,
                "waterDedupedCount": deduped_count,
            },
            raw_reference=retrieval,
        )
        if water_warning:
            water_dataset.warnings = [*water_dataset.warnings, water_warning]
            water_dataset.quality_status = "DEGRADED" if water_features else "INSUFFICIENT"
        result = {
            "roads": self._dataset(
                dataset_type="ROAD",
                features=roads_features,
                empty_warning="Overpass 实时查询未返回区域内道路数据",
                empty_quality="INSUFFICIENT",
                extra={"networkType": "all-road-highway", "retrievalMethod": OSM_OVERPASS_LIVE, "bbox": [min_lon, min_lat, max_lon, max_lat], "provenance": road_provenance},
                raw_reference=retrieval,
            ),
            "waterways": water_dataset,
            "bridges": self._dataset(
                dataset_type="BRIDGE_TUNNEL",
                features=bridge_features,
                empty_warning="Overpass 实时查询未发现 bridge/tunnel 标签：跨河连通性证据不足",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_OVERPASS_LIVE, "bbox": [min_lon, min_lat, max_lon, max_lat], "provenance": bridge_provenance},
                raw_reference=retrieval,
            ),
            "barriers": self._dataset(
                dataset_type="WALKING_BARRIER",
                features=barrier_features,
                empty_warning="Overpass 实时查询未发现 railway/barrier 线性障碍：铁路/围栏穿越无法验证",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_OVERPASS_LIVE, "bbox": [min_lon, min_lat, max_lon, max_lat]},
                raw_reference=retrieval,
            ),
            "crossings": self._dataset(
                dataset_type="WALKING_CROSSING",
                features=crossing_features,
                empty_warning="Overpass 实时查询未返回过街节点（highway=crossing）：未计过街等待，实际过街延误未建模",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_OVERPASS_LIVE, "bbox": [min_lon, min_lat, max_lon, max_lat]},
                raw_reference=retrieval,
            ),
        }
        self._cache_set(cache_key, result)
        return result

    # ------------------------------------------------------- online OSM API fallback
    def _fetch_online_bundle(self, bbox: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]:
        """真实 OSM API 0.6 map 在线备用（Overpass 不可用时）。

        - 仅请求 bbox 内的真实 OSM 数据（ODbL），不生成/模拟任何要素；
        - 解析 XML 的 nodes/ways/tags → 相同 schema 的 UnifiedDataset（路段/水系/桥隧）；
        - 不计算步行路网连通性诊断（实时模式仅返回道路/水系几何；不可用只是一条 disclosure）。
        """
        import xml.etree.ElementTree as ET

        import requests

        min_lon, min_lat, max_lon, max_lat = bbox
        area_deg2 = (max_lon - min_lon) * (max_lat - min_lat)
        if area_deg2 > self.online_max_bbox_area:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"分析区域 bbox 过大（{area_deg2:.4f} 平方度），超出在线 OSM API 兜底限制 {self.online_max_bbox_area} 平方度；请缩小分析范围",
                {"provider": "OSM_API", "areaDegrees2": area_deg2, "maxAreaDegrees2": self.online_max_bbox_area},
                status_code=422,
            )
        cache_key = (min_lon, min_lat, max_lon, max_lat)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        remaining = self._online_cooldown_until - time.monotonic()
        if remaining > 0:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"在线 OSM API 最近请求失败，处于冷却期（约 {int(math.ceil(remaining))} 秒后重试）",
                {"provider": "OSM_API", "cooldownSeconds": round(remaining, 1)},
                status_code=503,
            )
        response = None
        last_error: Exception | None = None
        for attempt in range(1, self.online_max_attempts + 1):
            try:
                response = requests.get(
                    self.online_api_url,
                    params={"bbox": f"{min_lon},{min_lat},{max_lon},{max_lat}"},
                    headers={
                "User-Agent": "CityDomainBrain/3.0 (OSM realtime Overpass/OSM API fallback)",
                        "Accept": "application/xml,text/xml,*/*",
                    },
                    timeout=self.online_timeout,
                )
                # 公共 OSM API 偶发 429/5xx：有限重试；客户端错误（如 bbox 过大 400）不重试
                if response.status_code in (429, 500, 502, 503, 504) and attempt < self.online_max_attempts:
                    last_error = AppError(
                        "DATA_PROVIDER_ERROR",
                        f"在线 OSM API 暂时不可用（HTTP {response.status_code}）",
                        {"provider": "OSM_API", "status": response.status_code, "attempt": attempt},
                        status_code=502,
                    )
                    time.sleep(float(attempt))
                    continue
                break
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= self.online_max_attempts:
                    raise AppError(
                        "DATA_PROVIDER_ERROR",
                        f"在线 OSM API 网络请求失败（已重试 {self.online_max_attempts} 次）：{type(exc).__name__}: {exc}",
                        {"provider": "OSM_API", "attempts": attempt},
                        status_code=502,
                    ) from exc
                logger.warning("在线 OSM API 网络错误，重试 %s/%s：%s", attempt, self.online_max_attempts, type(exc).__name__)
                time.sleep(float(attempt))
        if response is None:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"在线 OSM API 未返回响应：{type(last_error).__name__ if last_error else 'unknown'}",
                {"provider": "OSM_API", "attempts": self.online_max_attempts},
                status_code=502,
            )
        if response.status_code != 200:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"在线 OSM API 返回 HTTP {response.status_code}（bbox 可能过大或节点数超过 API 限制）",
                {"provider": "OSM_API", "status": response.status_code, "url": self.online_api_url},
                status_code=502,
            )
        try:
            root = ET.fromstring(response.content)
        except Exception as exc:  # noqa: BLE001
            raise AppError("DATA_PROVIDER_ERROR", f"在线 OSM API 返回无法解析的 XML：{type(exc).__name__}", {"provider": "OSM_API"}, status_code=502) from exc
        nodes: dict[str, tuple[float, float]] = {}
        for node in root.findall("node"):
            node_id = node.get("id")
            if node_id is not None:
                nodes[node_id] = (float(node.get("lon")), float(node.get("lat")))
        roads_features: list[dict[str, Any]] = []
        water_features: list[dict[str, Any]] = []
        bridge_features: list[dict[str, Any]] = []
        barrier_features: list[dict[str, Any]] = []
        for way in root.findall("way"):
            tags = {tag.get("k"): tag.get("v") for tag in way.findall("tag") if tag.get("k")}
            refs = [nd.get("ref") for nd in way.findall("nd")]
            coords = [nodes[ref] for ref in refs if ref is not None and ref in nodes]
            if len(coords) < 2:
                continue
            is_closed = len(coords) >= 4 and coords[0] == coords[-1]
            is_water_area = tags.get("natural") == "water"
            is_waterway = "waterway" in tags
            is_bridge = "bridge" in tags and str(tags.get("bridge", "")).lower() not in ("no", "false", "0")
            is_tunnel = "tunnel" in tags and str(tags.get("tunnel", "")).lower() not in ("no", "false", "0")
            if "highway" in tags or is_waterway or is_bridge or is_tunnel or is_water_area:
                if is_water_area and is_closed:
                    geometry: dict[str, Any] = {"type": "Polygon", "coordinates": [coords]}
                else:
                    geometry = {"type": "LineString", "coordinates": coords}
                feature = {"type": "Feature", "geometry": geometry, "properties": {}}
            else:
                continue
            if "highway" in tags:
                props = {
                    key: tags.get(key)
                    for key in (
                        "name", "highway", "oneway", "lanes", "foot", "access", "sidewalk",
                        "motor_vehicle", "vehicle", "bridge", "tunnel", "layer", "surface",
                        "service", "junction", "ford", "crossing",
                    )
                    if tags.get(key) is not None
                }
                roads_features.append({**feature, "properties": props})
            if is_water_area or is_waterway:
                kind = "water_area" if is_water_area else "waterway"
                keys = ("name", "natural", "water") if is_water_area else ("name", "waterway")
                props = {key: tags.get(key) for key in keys if tags.get(key) is not None}
                props["kind"] = kind
                water_features.append({**feature, "properties": props})
            if is_bridge or is_tunnel:
                kind = "bridge" if is_bridge else "tunnel"
                keys = ("name", "highway", kind, "layer")
                props = {key: tags.get(key) for key in keys if tags.get(key) is not None}
                props["kind"] = kind
                bridge_features.append({**feature, "properties": props})
            if "railway" in tags or "barrier" in tags:
                barrier_kind = "railway" if "railway" in tags else "barrier"
                barrier_props = {
                    "kind": barrier_kind,
                    **{
                        key: tags.get(key)
                        for key in ("railway", "barrier", "bridge", "tunnel", "layer", "name")
                        if tags.get(key) is not None
                    },
                }
                barrier_features.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords}, "properties": barrier_props})
        retrieval = f"OSM API 0.6 map 在线实时兜底（{self.online_api_url}?bbox={min_lon},{min_lat},{max_lon},{max_lat}）"
        fetched_at = utc_now_iso()
        water_partial_reason = "OSM API 0.6 XML 备用仅解析 way，未解析 relation 水体；需结合高德公园/湖泊 POI 近似排除并实地核查"
        road_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_API_MAP_FALLBACK, fetched_at=fetched_at,
            completeness="COMPLETE" if roads_features else "NO_DATA",
            degradation_reason=None if roads_features else "OSM API 在线备用未返回道路",
        )
        water_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_API_MAP_FALLBACK, fetched_at=fetched_at,
            completeness="PARTIAL", degradation_reason=water_partial_reason,
        )
        bridge_provenance = build_provenance(
            data_source="OSM", retrieval_method=OSM_API_MAP_FALLBACK, fetched_at=fetched_at,
            completeness="COMPLETE" if bridge_features else "NO_DATA",
            degradation_reason=None if bridge_features else "OSM API 在线备用未发现 bridge/tunnel 标签",
        )
        water_dataset = self._dataset(
            dataset_type="WATERWAY",
            features=water_features,
            empty_warning="OSM API 在线兜底未返回区域内水系数据（可能无水体或数据缺失）",
            empty_quality="INSUFFICIENT",
            extra={
                "retrievalMethod": OSM_API_MAP_FALLBACK,
                "bbox": list(bbox),
                "provenance": water_provenance,
                "waterCompleteness": "PARTIAL",
                "waterIssues": ["osm_api_relations_not_parsed"],
            },
            raw_reference=retrieval,
        )
        water_dataset.warnings = [*water_dataset.warnings, water_partial_reason]
        water_dataset.quality_status = "DEGRADED" if water_features else "INSUFFICIENT"
        online_result = {
            "roads": self._dataset(
                dataset_type="ROAD",
                features=roads_features,
                empty_warning="OSM API 在线兜底未返回区域内道路数据",
                empty_quality="INSUFFICIENT",
                extra={"networkType": "all-road-highway", "retrievalMethod": OSM_API_MAP_FALLBACK, "bbox": list(bbox), "provenance": road_provenance},
                raw_reference=retrieval,
            ),
            "waterways": water_dataset,
            "bridges": self._dataset(
                dataset_type="BRIDGE_TUNNEL",
                features=bridge_features,
                empty_warning="OSM API 在线兜底未发现 bridge/tunnel 标签：跨河连通性证据不足",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_API_MAP_FALLBACK, "bbox": list(bbox), "provenance": bridge_provenance},
                raw_reference=retrieval,
            ),
            "barriers": self._dataset(
                dataset_type="WALKING_BARRIER",
                features=barrier_features,
                empty_warning="OSM API 在线兜底未发现 railway/barrier 线性障碍：铁路/围栏穿越无法验证",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": OSM_API_MAP_FALLBACK, "bbox": list(bbox)},
                raw_reference=retrieval,
            ),
        }
        self._cache_set(cache_key, online_result)
        return online_result

    def _dataset(
        self,
        *,
        dataset_type: str,
        features: list[dict[str, Any]],
        empty_warning: str,
        empty_quality: str,
        extra: dict[str, Any] | None = None,
        raw_reference: str | None = None,
    ) -> UnifiedDataset:
        warnings: list[str] = []
        quality = "GOOD"
        if not features:
            quality = empty_quality
            warnings.append(empty_warning)
        return UnifiedDataset(
            dataset_id=make_dataset_id("OSM", dataset_type),
            dataset_type=dataset_type,
            provider="OSM",
            data_mode="REAL",
            source_crs="EPSG:4326",
            source_coordinate_system="WGS84",
            internal_crs="EPSG:4326",
            transformation_applied=[],
            feature_count=len(features),
            quality_status=quality,
            warnings=warnings,
            license_metadata=dict(OSM_LICENSE),
            raw_reference=raw_reference or "OSM 实时数据源",
            geojson={"type": "FeatureCollection", "features": features},
            meta=extra or {},
        )

    def fetch_walking_network_stats(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, Any]:
        """实时 OSM 模式不提供本地 pyrosm 步行路网图，明确返回不可用（不读取本地 PBF）。"""
        self._ensure_available()
        return {
            "available": False,
            "status": "NOT_AVAILABLE",
            "warnings": ["实时 OSM 模式未构建本地步行路网图（仅实时查询道路/水系几何）；不计算步行连通性诊断"],
        }
