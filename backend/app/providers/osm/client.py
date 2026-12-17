"""OSM Provider：读取本地 PBF（pyrosm），不依赖公共 Overpass。

阶段 0 实测公共 Overpass 不可用，因此正式实现使用本地 PBF。原始 OSM 坐标为 WGS84。
读取结果按 wgs84 bbox 在进程内短时缓存（仅内存、不落盘，遵守 ODbL 署名要求）。
"""

from __future__ import annotations

import logging
import math
import threading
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
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.enabled and self.pbf_path.exists()

    def _ensure_available(self) -> None:
        if not self.enabled:
            raise AppError("DATA_PROVIDER_ERROR", "OSM 数据源已禁用（OSM_ENABLED=false）", {"provider": "OSM"}, 503)
        if not self.pbf_path.exists():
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
            raise AppError(
                "DATA_PROVIDER_ERROR",
                f"读取 OSM 本地数据失败：{type(exc).__name__}: {exc}",
                {"provider": "OSM", "path": str(self.pbf_path)},
                status_code=502,
            ) from exc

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
        return result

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
            raw_reference=str(self.pbf_path),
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
