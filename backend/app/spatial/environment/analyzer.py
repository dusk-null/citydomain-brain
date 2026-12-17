"""环境感知摘要：道路长度/密度、水系面积、桥梁隧道标签、路网连通性诊断。

环境指标用于辅助理解与披露限制；不参与欧氏覆盖指标的计算。
"""

from __future__ import annotations

import math
from typing import Any

from shapely.geometry import shape

from app.domain.dataset import UnifiedDataset
from app.spatial.coordinate.projection import project_to_metric


def _line_length_km(geojson: dict[str, Any] | None, epsg: int) -> float:
    if not geojson:
        return 0.0
    total_m = 0.0
    for feature in geojson.get("features", []):
        geom_dict = feature.get("geometry")
        if not geom_dict:
            continue
        try:
            geom = shape(geom_dict)
        except Exception:  # noqa: BLE001
            continue
        if geom.is_empty or geom.geom_type not in ("LineString", "MultiLineString", "Polygon", "MultiPolygon"):
            continue
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            # 环境线数据只统计线要素长度，面要素交给面积统计
            continue
        metric, _ = project_to_metric(geom, epsg)
        total_m += float(metric.length)
    return total_m / 1000.0


def _polygon_area_km2(geojson: dict[str, Any] | None, epsg: int) -> float:
    if not geojson:
        return 0.0
    total_m2 = 0.0
    for feature in geojson.get("features", []):
        geom_dict = feature.get("geometry")
        if not geom_dict:
            continue
        try:
            geom = shape(geom_dict)
        except Exception:  # noqa: BLE001
            continue
        if geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        metric, _ = project_to_metric(geom, epsg)
        total_m2 += float(metric.area)
    return total_m2 / 1_000_000.0


def analyze_environment(
    *,
    region_area_square_meters: float,
    epsg: int,
    datasets: dict[str, UnifiedDataset | None],
    network_stats: dict[str, Any] | None,
    network_diagnostics_reason: str | None = None,
    data_mode: str = "REAL",
) -> dict[str, Any]:
    area_km2 = region_area_square_meters / 1_000_000.0
    roads = datasets.get("roads")
    waterways = datasets.get("waterways")
    bridges = datasets.get("bridges")

    road_km = _line_length_km(roads.geojson if roads else None, epsg)
    road_density = road_km / area_km2 if area_km2 > 0 else 0.0
    water_area_km2 = _polygon_area_km2(waterways.geojson if waterways else None, epsg)
    water_length_km = _line_length_km(waterways.geojson if waterways else None, epsg)

    bridge_count = 0
    tunnel_count = 0
    if bridges and bridges.geojson:
        for feature in bridges.geojson.get("features", []):
            props = feature.get("properties", {}) or {}
            kind = str(props.get("kind", "")).lower()
            if kind == "bridge":
                bridge_count += 1
            elif kind == "tunnel":
                tunnel_count += 1
            else:
                bridge_count += 1

    warnings: list[str] = []
    if data_mode == "MOCK":
        warnings.append("MOCK 模式：环境数据为模拟生成，仅用于演示流程，不代表真实地理事实")
    if roads is None or roads.feature_count == 0:
        warnings.append("道路数据缺失：无法计算道路密度，候选点道路可达性维度不可用")
    if waterways is None or waterways.feature_count == 0:
        warnings.append("水系数据为空：可能区域内无水体，或数据源缺失")
    if bridge_count == 0 and tunnel_count == 0 and data_mode != "MOCK":
        warnings.append("未发现桥梁/隧道标签：跨河连通性证据不足（不能推断现实中没有桥梁）")
    if network_stats is None:
        warnings.append("路网连通性诊断不可用：" + (network_diagnostics_reason or "未执行（可能是 MOCK 模式或数据缺失），网络可达性未启用"))
    elif network_stats.get("available"):
        warnings.extend(network_stats.get("warnings", []))

    environment = {
        "areaSquareKilometers": round(area_km2, 4),
        "roadLengthKilometers": round(road_km, 4),
        "roadDensityKmPerKm2": round(road_density, 4),
        "roadFeatureCount": roads.feature_count if roads else 0,
        "waterFeatureCount": waterways.feature_count if waterways else 0,
        "waterAreaSquareKilometers": round(water_area_km2, 6),
        "waterLengthKilometers": round(water_length_km, 4),
        "bridgeCount": bridge_count,
        "tunnelCount": tunnel_count,
        "network": network_stats if network_stats is not None else {"available": False, "status": "NOT_AVAILABLE"},
        "networkCoverageEnabled": False,
        "networkCoverageNote": "MVP 未启用网络距离覆盖；覆盖指标为欧氏距离缓冲口径，不代表真实道路可达性或步行时间",
        "bridgeEvidenceNote": "桥梁/隧道数量为 OSM 中带 bridge/tunnel 标签的要素（way）计数，同一结构可能分为多段，不等于独立桥梁/隧道座数；缺失标签不代表现实中没有桥梁，跨河连通性仍需实地核查",
        "dataMode": data_mode,
        "warnings": warnings,
        "summary": (
            f"区域面积约 {area_km2:.2f} km²；道路长度约 {road_km:.1f} km（密度 {road_density:.1f} km/km²）；"
            f"水系要素 {waterways.feature_count if waterways else 0} 个；"
            f"桥梁标签 {bridge_count} 处、隧道标签 {tunnel_count} 处；"
            f"{'路网诊断已完成' if network_stats and network_stats.get('available') else '路网诊断不可用'}。"
        ),
    }
    if network_stats and network_stats.get("available"):
        environment["networkSummary"] = (
            f"节点 {network_stats.get('nodeCount')} 个、边 {network_stats.get('edgeCount')} 条、"
            f"连通分量 {network_stats.get('connectedComponentCount')} 个、"
            f"最大分量占比 {network_stats.get('largestComponentRatio', 0):.1%}、"
            f"悬挂节点占比 {network_stats.get('deadEndRatio', 0):.1%}"
        )
    if not math.isfinite(environment["roadDensityKmPerKm2"]):
        environment["roadDensityKmPerKm2"] = 0.0
    return environment
