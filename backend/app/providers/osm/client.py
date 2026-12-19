"""OSM Provider：读取本地 PBF（pyrosm），不依赖公共 Overpass。

阶段 0 实测公共 Overpass 不可用，因此正式实现使用本地 PBF。原始 OSM 坐标为 WGS84。
读取结果按 wgs84 bbox 在进程内短时缓存（仅内存、不落盘，遵守 ODbL 署名要求）。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.spatial.network.graph import analyze_network_graph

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
        self.pbf_path = Path(settings.osm_pbf_path)
        self.enabled = settings.osm_enabled
        self.online_enabled = bool(getattr(settings, "osm_online_fallback_enabled", False))
        self.online_api_url = str(getattr(settings, "osm_online_api_url", "https://api.openstreetmap.org/api/0.6/map"))
        self.online_timeout = float(getattr(settings, "osm_online_timeout_seconds", 30.0))
        self.online_max_attempts = max(1, int(getattr(settings, "osm_online_max_attempts", 3)))
        self.online_failure_cooldown = max(0.0, float(getattr(settings, "osm_online_failure_cooldown_seconds", 300.0)))
        self._online_cooldown_until = 0.0
        self.online_max_bbox_area = float(getattr(settings, "osm_online_max_bbox_area_degrees", 0.2))
        self._online_cache: dict[tuple[float, float, float, float], dict[str, UnifiedDataset]] = {}
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.enabled and (self.pbf_path.exists() or self.online_enabled)

    def _ensure_available(self) -> None:
        if not self.enabled:
            raise AppError("DATA_PROVIDER_ERROR", "OSM 数据源已禁用（OSM_ENABLED=false）", {"provider": "OSM"}, 503)
        if not self.pbf_path.exists():
            if self.online_enabled:
                return
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"OSM 本地 PBF 文件不存在：{self.pbf_path}",
                {"provider": "OSM", "path": str(self.pbf_path)},
                503,
            )

    def fetch_bundle(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]:
        """一次读取 PBF，返回 roads/waterways/bridges 三类标准化数据集（源坐标 WGS84）。"""
        self._ensure_available()
        bbox = [float(v) for v in bbox_wgs84]
        if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
            raise AppError("DATA_PROVIDER_ERROR", "OSM 查询 bbox 非法", {"bbox": bbox}, 400)
        roads = water_area = waterways = bridge_ways = tunnel_ways = None
        local_error: Exception | None = None
        try:
            from pyrosm import OSM

            with self._lock:
                osm = OSM(str(self.pbf_path), bounding_box=bbox)
                roads = self._safe_ways(osm, {"highway": True}, "roads")
                water_area = self._safe_ways(osm, {"natural": ["water"]}, "water_area")
                waterways = self._safe_ways(osm, {"waterway": True}, "waterway")
                bridge_ways = self._safe_ways(osm, {"bridge": True}, "bridge")
                tunnel_ways = self._safe_ways(osm, {"tunnel": True}, "tunnel")
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            local_error = exc
            logger.warning("读取 OSM 本地 PBF 失败：%s: %s", type(exc).__name__, exc)

        result: dict[str, UnifiedDataset] = {}
        result["roads"] = self._dataset(
            dataset_type="ROAD",
            features=_gdf_to_features(roads, ["name", "highway", "oneway", "lanes"]),
            empty_warning="OSM 未返回区域内道路数据（bbox 内无 highway 要素）",
            empty_quality="INSUFFICIENT",
            extra={"networkType": "all-road-highway"},
        )
        water_features = _gdf_to_features(water_area, ["name", "natural", "water"], kind="water_area") + _gdf_to_features(waterways, ["name", "waterway"], kind="waterway")
        result["waterways"] = self._dataset(
            dataset_type="WATERWAY",
            features=water_features,
            empty_warning="OSM 未返回区域内水系数据（natural=water 或 waterway 要素为空；可能无水体或数据缺失）",
            empty_quality="INSUFFICIENT",
        )
        bridge_features = _gdf_to_features(bridge_ways, ["name", "highway", "bridge", "layer"], kind="bridge") + _gdf_to_features(tunnel_ways, ["name", "highway", "tunnel", "layer"], kind="tunnel")
        result["bridges"] = self._dataset(
            dataset_type="BRIDGE_TUNNEL",
            features=bridge_features,
            empty_warning="OSM 未发现 bridge/tunnel 标签：跨河连通性证据不足（不能据此推断现实中没有桥梁）",
            empty_quality="DEGRADED",
        )
        # 本地 PBF 只覆盖广东省；其他区域（如河南师范大学）在本地结果无道路时改走真实 OSM API 兜底。
        # 仍然只用真实数据：在线失败则保留本地空结果，由 MapDataService 显式 DATA_INSUFFICIENT 失败，绝不静默 MOCK。
        if result["roads"].feature_count == 0 and self.online_enabled:
            try:
                online = self._fetch_online_bundle(tuple(bbox))
                if online["roads"].feature_count > 0:
                    logger.info("OSM 在线 API 兜底成功 bbox=%s roads=%s", bbox, online["roads"].feature_count)
                    return online
                logger.warning("OSM 在线 API 兜底未返回道路 bbox=%s", bbox)
            except Exception as exc:  # noqa: BLE001
                logger.warning("OSM 在线 API 兜底失败 bbox=%s：%s: %s", bbox, type(exc).__name__, exc)
                if self.online_failure_cooldown > 0:
                    self._online_cooldown_until = time.monotonic() + self.online_failure_cooldown
                warning = f"OSM 本地 PBF 无该区域道路，在线 OSM API 兜底失败：{type(exc).__name__}"
                result["roads"] = result["roads"].model_copy(update={"warnings": [*result["roads"].warnings, warning]})
        if local_error is not None and result["roads"].feature_count == 0:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"读取 OSM 本地数据失败：{type(local_error).__name__}: {local_error}",
                {"provider": "OSM", "path": str(self.pbf_path)},
                status_code=502,
            ) from local_error
        return result

    # ------------------------------------------------------- online OSM API fallback
    def _fetch_online_bundle(self, bbox: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]:
        """真实 OSM API 0.6 map 在线兜底（用于本地 PBF 覆盖范围外，例如河南省）。

        - 仅请求 bbox 内的真实 OSM 数据（ODbL），不生成/模拟任何要素；
        - 解析 XML 的 nodes/ways/tags → 与本地 PBF 相同 schema 的 UnifiedDataset（路段/水系/桥隧）；
        - 不计算路网连通性诊断（fetch_walking_network_stats 仍走本地 PBF；不可用只是一条 disclosure）。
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
        with self._lock:
            cached = self._online_cache.get(cache_key)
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
                        "User-Agent": "CityDomainBrain/3.0 (+local demo; real OSM API fallback for areas outside local PBF)",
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
                props = {key: tags.get(key) for key in ("name", "highway", "oneway", "lanes") if tags.get(key) is not None}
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
        retrieval = f"OSM API 0.6 map 在线实时兜底（{self.online_api_url}?bbox={min_lon},{min_lat},{max_lon},{max_lat}）"
        online_result = {
            "roads": self._dataset(
                dataset_type="ROAD",
                features=roads_features,
                empty_warning="OSM API 在线兜底未返回区域内道路数据",
                empty_quality="INSUFFICIENT",
                extra={"networkType": "all-road-highway", "retrievalMethod": "OSM_API_MAP_FALLBACK", "bbox": list(bbox)},
                raw_reference=retrieval,
            ),
            "waterways": self._dataset(
                dataset_type="WATERWAY",
                features=water_features,
                empty_warning="OSM API 在线兜底未返回区域内水系数据（可能无水体或数据缺失）",
                empty_quality="INSUFFICIENT",
                extra={"retrievalMethod": "OSM_API_MAP_FALLBACK", "bbox": list(bbox)},
                raw_reference=retrieval,
            ),
            "bridges": self._dataset(
                dataset_type="BRIDGE_TUNNEL",
                features=bridge_features,
                empty_warning="OSM API 在线兜底未发现 bridge/tunnel 标签：跨河连通性证据不足",
                empty_quality="DEGRADED",
                extra={"retrievalMethod": "OSM_API_MAP_FALLBACK", "bbox": list(bbox)},
                raw_reference=retrieval,
            ),
        }
        with self._lock:
            self._online_cache[cache_key] = online_result
        return online_result

    def _safe_ways(self, osm: Any, custom_filter: dict[str, Any], label: str) -> Any:
        try:
            return osm.get_data_by_custom_criteria(
                custom_filter=custom_filter,
                keep_nodes=False,
                keep_ways=True,
                keep_relations=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("OSM extraction %s failed: %s", label, exc)
            if label == "roads":
                raise AppError(
                    "DATA_PROVIDER_ERROR",
                    f"OSM 道路要素读取失败：{type(exc).__name__}: {exc}",
                    {"provider": "OSM", "layer": label},
                    status_code=502,
                ) from exc
            if label == "bridge":
                return None
            raise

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
            raw_reference=raw_reference or str(self.pbf_path),
            geojson={"type": "FeatureCollection", "features": features},
            meta=extra or {},
        )

    def fetch_walking_network_stats(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, Any]:
        """构建步行路网图并返回连通性诊断；失败不抛出，以 available=False + warning 返回。"""
        self._ensure_available()
        bbox = [float(v) for v in bbox_wgs84]
        try:
            from pyrosm import OSM

            with self._lock:
                osm = OSM(str(self.pbf_path), bounding_box=bbox)
                nodes, edges = osm.get_network(network_type="walking", nodes=True)
                if edges is None or len(edges) == 0:
                    return {
                        "available": False,
                        "status": "INSUFFICIENT",
                        "warnings": ["OSM 步行路网为空，无法进行连通性诊断"],
                    }
                graph = osm.to_graph(nodes, edges, graph_type="networkx")
            stats = analyze_network_graph(graph)
            stats["networkType"] = "walking"
            stats["source"] = "OSM"
            stats["extraction"] = "pyrosm.get_network(network_type='walking') -> to_graph(networkx)"
            return stats
        except Exception as exc:  # noqa: BLE001
            logger.warning("OSM network diagnostics failed: %s", exc)
            return {
                "available": False,
                "status": "ERROR",
                "warnings": [f"OSM 路网连通性诊断失败：{type(exc).__name__}: {exc}"],
            }
