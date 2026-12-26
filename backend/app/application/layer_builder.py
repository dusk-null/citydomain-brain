"""构建独立 GeoJSON 图层（内部统一 WGS84 输出，接口按层懒加载）。

图层元数据字段（03 号文档）：layerId、layerType、title、source、featureCount、
coordinateSystem、qualityStatus、warnings、dataMode、updatedAt。
"""

from __future__ import annotations

from typing import Any

from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from app.domain.events import utc_now_iso
from app.spatial.coordinate.projection import unproject_from_metric
from app.spatial.geometry.validator import geojson_from_shape

COORDINATE_SEMANTIC = "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）"

# 已移除的地图图层：新任务不再生成；旧任务存储的图层在接口层过滤，前端不再展示。
REMOVED_LAYER_IDS = frozenset({"demand_proxy", "walking_blind_spots", "walking_after_coverage"})


def _fc(features: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": features}


def _layer(
    *,
    layer_id: str,
    layer_type: str,
    title: str,
    source: str,
    features: list[dict[str, Any]],
    quality_status: str,
    warnings: list[str],
    data_mode: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "layerId": layer_id,
        "layerType": layer_type,
        "title": title,
        "source": source,
        "featureCount": len(features),
        "coordinateSystem": "WGS84",
        "coordinateSemantic": COORDINATE_SEMANTIC,
        "qualityStatus": quality_status,
        "warnings": warnings,
        "dataMode": data_mode,
        "updatedAt": utc_now_iso(),
        "geojson": _fc(features),
        "isProxy": False,
    }
    if extra:
        payload.update(extra)
    return payload


def _point_features_from_dataset(dataset, extra_props: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    for feature in (dataset.geojson or {}).get("features", []):
        props = dict(feature.get("properties") or {})
        if extra_props:
            props.update(extra_props)
        features.append({"type": "Feature", "geometry": feature["geometry"], "properties": props})
    return features



_SLOPE_LAYER_MAX_FEATURES = 4000
_SLOPE_SOURCE_LABELS = {"DEM_SAMPLED": "DEM 采样", "TAGGED": "OSM incline 标签", "FLAT": "平地（未采样/无坡度）"}


def _slope_bucket(percent: float) -> str:
    """坡度分级（百分比）：<2 平缓，2–5 缓坡，5–8 中坡，≥8 陡坡。"""
    value = abs(float(percent))
    if value < 2.0:
        return "FLAT"
    if value < 5.0:
        return "GENTLE"
    if value < 8.0:
        return "MODERATE"
    return "STEEP"


def _walking_slope_layer(network, *, warnings: list[str], data_mode: str) -> dict[str, Any] | None:
    """把步行网络真实边导出为坡度图层（WGS84 LineString，逐边坡度/来源/分级）。"""
    edge_lines = list(getattr(network, "edge_lines", None) or [])
    edge_nodes = list(getattr(network, "edge_nodes", None) or [])
    graph = getattr(network, "graph", None)
    epsg = int(getattr(network, "epsg", 4326) or 4326)
    if graph is None or not edge_lines:
        return None
    features: list[dict[str, Any]] = []
    for idx, line in enumerate(edge_lines):
        if len(features) >= _SLOPE_LAYER_MAX_FEATURES:
            break
        if idx >= len(edge_nodes):
            break
        u, v = edge_nodes[idx]
        if not graph.has_edge(u, v):
            continue
        attrs = graph[u][v]
        try:
            wgs_line = unproject_from_metric(line, epsg)
            coords = [[round(float(x), 7), round(float(y), 7)] for x, y in wgs_line.coords]
        except Exception:  # noqa: BLE001 - 单条边转换失败跳过
            continue
        if len(coords) < 2:
            continue
        slope_percent = round(abs(float(attrs.get("slopePercent") or 0.0)), 2)
        slope_source = str(attrs.get("slopeSource") or "FLAT")
        slope_factor = round(float(attrs.get("slopeFactor") or 1.0), 3)
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords},
                "properties": {
                    "edgeId": idx,
                    "highway": attrs.get("highway"),
                    "lengthMeters": round(float(attrs.get("lengthMeters") or 0.0), 1),
                    "slopePercent": slope_percent,
                    "slopeBucket": _slope_bucket(slope_percent),
                    "slopeFactor": slope_factor,
                    "slopeSource": slope_source,
                    "sourceLabel": _SLOPE_SOURCE_LABELS.get(slope_source, slope_source),
                    "slopeDirection": attrs.get("slopeDirection") or ("FLAT" if slope_percent <= 0 else None),
                    "demElevationDeltaMeters": attrs.get("demElevationDeltaMeters"),
                    "steps": bool(attrs.get("steps")),
                    "crossingWaitSeconds": round(float(attrs.get("crossingWaitSeconds") or 0.0), 2),
                    "trafficStatus": attrs.get("trafficStatus"),
                },
            }
        )
    if not features:
        return None
    quality = getattr(network, "quality", None) or {}
    slope_warnings = [
        "坡度来自 OSM incline 标签或公共 DEM 端点高差估算（非实测）；平地表示无标签/短边/无高程路段，展示为 0%",
    ]
    if len(edge_lines) > _SLOPE_LAYER_MAX_FEATURES:
        slope_warnings.append(f"步行边超过 {_SLOPE_LAYER_MAX_FEATURES} 条，坡度图层仅展示前 {_SLOPE_LAYER_MAX_FEATURES} 条")
    if str(quality.get("demStatus") or "") in {"UNAVAILABLE", "PARTIAL", "NOT_ENABLED", "SAMPLE_LIMITED"}:
        slope_warnings.append(f"DEM 采样状态：{quality.get('demStatus')}（部分或无坡度路段按平地显示）")
    return _layer(
        layer_id="walking_slopes",
        layer_type="walking_slopes",
        title="步行道路坡度（DEM/OSM）",
        source="WALKING_NETWORK",
        features=features,
        quality_status=str(quality.get("status") or "DEGRADED"),
        warnings=slope_warnings + list(warnings),
        data_mode=data_mode,
        extra={
            "demStatus": quality.get("demStatus"),
            "slopeSourceCounts": dict(quality.get("slopeSourceCounts") or {}),
            "demSampledEdgeCount": int(quality.get("demSampledEdgeCount") or 0),
            "maxSlopePercent": float(quality.get("inclineMaxPercent") or 0.0),
            "slopeThresholdsPercent": {"GENTLE": 2.0, "MODERATE": 5.0, "STEEP": 8.0},
            "note": "按边显示坡度百分比：<2% 平缓 / 2–5% 缓坡 / 5–8% 中坡 / ≥8% 陡坡；悬浮路段查看来源与高差",
        },
    )


def build_layers(ws, *, effective_mode: str, facility_label: str = "药店") -> list[dict[str, Any]]:
    layers: list[dict[str, Any]] = []
    facility_label = (facility_label or "药店").strip() or "药店"
    region = ws.region
    datasets = ws.datasets
    coverage = ws.coverage
    mode = effective_mode
    mock_note = "MOCK 模拟数据，仅用于演示" if mode == "MOCK" else None

    # ---------------------------------------------------------------- region
    region_props = {
        "regionId": region.regionId,
        "name": region.name,
        "regionType": region.regionType.value if hasattr(region.regionType, "value") else str(region.regionType),
        "areaSquareMeters": region.areaSquareMeters,
        "source": region.source,
        "sourceCoordinateSystem": region.sourceCoordinateSystem,
    }
    layers.append(
        _layer(
            layer_id="region",
            layer_type="region",
            title="分析区域边界",
            source=region.sourceProvider,
            features=[{"type": "Feature", "geometry": region.geometry, "properties": region_props}],
            quality_status="DEGRADED" if region.repairOperations else "GOOD",
            warnings=list(region.warnings),
            data_mode=mode,
        )
    )

    # ------------------------------------------------------------ facilities
    ds = datasets.get("pharmacies")
    if ds is not None:
        layers.append(
            _layer(
                layer_id="facilities",
                layer_type="facility",
                title=f"现有{facility_label} POI",
                source=ds.provider,
                features=_point_features_from_dataset(ds),
                quality_status=ds.quality_status,
                warnings=list(ds.warnings),
                data_mode=ds.data_mode,
                extra={"provider": ds.provider, "attribution": (ds.license_metadata or {}).get("attribution", "")},
            )
        )

    # ------------------------------------------- road / water / bridge layers
    for layer_id, dataset_key, title, layer_type in (
        ("roads", "roads", "道路", "road"),
        ("waterways", "waterways", "水系", "waterway"),
        ("bridges", "bridges", "桥梁/隧道", "bridge_tunnel"),
    ):
        ds = datasets.get(dataset_key)
        if ds is None:
            continue
        layers.append(
            _layer(
                layer_id=layer_id,
                layer_type=layer_type,
                title=title,
                source=ds.provider,
                features=list((ds.geojson or {}).get("features", [])),
                quality_status=ds.quality_status,
                warnings=list(ds.warnings),
                data_mode=ds.data_mode,
                extra={"provider": ds.provider, "attribution": (ds.license_metadata or {}).get("attribution", "")},
            )
        )

    # ------------------------------------------------------ coverage / gaps
    if coverage is not None:
        coverage_geom, uncovered_geom = _coverage_geoms_wgs84(coverage)
        cov_warnings = ["欧氏距离覆盖：UTM 米制投影下服务半径缓冲区并集与区域求交，不代表真实道路可达性或步行时间"]
        if mock_note:
            cov_warnings.append(mock_note)
        coverage_features: list[dict[str, Any]] = []
        if not coverage_geom.is_empty:
            coverage_features.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(coverage_geom),
                    "properties": {
                        "kind": "covered",
                        "areaSquareMeters": round(coverage.covered_area_square_meters, 2),
                        "areaSquareKilometers": round(coverage.covered_area_square_meters / 1e6, 4),
                        "areaCoverageRatio": round(coverage.area_coverage_ratio, 6),
                        "thresholdMeters": coverage.threshold_meters,
                        "distanceType": "EUCLIDEAN",
                    },
                }
            )
        layers.append(
            _layer(
                layer_id="coverage",
                layer_type="coverage",
                title="现有服务覆盖区域（欧氏距离）",
                source="DERIVED",
                features=coverage_features,
                quality_status="GOOD",
                warnings=cov_warnings,
                data_mode=mode,
                extra={"method": "EUCLIDEAN_BUFFER_UNION", "thresholdMeters": coverage.threshold_meters},
            )
        )
        uncovered_features: list[dict[str, Any]] = []
        if not uncovered_geom.is_empty:
            uncovered_features.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(uncovered_geom),
                    "properties": {
                        "kind": "uncovered",
                        "areaSquareMeters": round(coverage.uncovered_area_square_meters, 2),
                        "areaSquareKilometers": round(coverage.uncovered_area_square_meters / 1e6, 4),
                        "thresholdMeters": coverage.threshold_meters,
                        "distanceType": "EUCLIDEAN",
                    },
                }
            )
        layers.append(
            _layer(
                layer_id="uncovered_areas",
                layer_type="uncovered",
                title="服务覆盖薄弱/未覆盖区域（欧氏缺口）",
                source="DERIVED",
                features=uncovered_features,
                quality_status="GOOD",
                warnings=cov_warnings,
                data_mode=mode,
                extra={"method": "EUCLIDEAN_BUFFER_UNION", "thresholdMeters": coverage.threshold_meters},
            )
        )

    # ------------------------------------------------------- walking slope layer
    walking = ws.walking_access or {}
    walking_network = getattr(ws, "walking_network", None)
    if walking_network is not None and getattr(walking_network, "available", False):
        slope_layer = _walking_slope_layer(walking_network, warnings=list(walking.get("warnings") or []), data_mode=mode)
        if slope_layer is not None:
            layers.append(slope_layer)

    # ------------------------------------------------------------ candidates
    if ws.candidate_result is not None:
        candidate_features: list[dict[str, Any]] = []
        _walking_candidate = {
            int(item.get("candidateIndex", -1)): item
            for item in ((ws.walking_access or {}).get("candidateSummaries") or [])
            if item.get("candidateIndex") is not None
        }
        for c in ws.candidate_result.candidates:
            candidate_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(c.lng, 7), round(c.lat, 7)]},
                    "properties": {
                        "candidateId": c.candidateId,
                        "rank": c.rank,
                        "score": c.score,
                        "selectedByOptimization": c.selectedByOptimization,
                        "optimizationRank": c.optimizationGroupRank,
                        "selectionGroup": "MCLP" if c.selectedByOptimization else "NOT_SELECTED",
                        "estimatedNewDemandWeight": round(c.estimatedNewDemandWeight, 6),
                        "generationSource": c.generationSource,
                        "locationNature": c.locationNature,
                        "walkingSnapped": bool(_walking_candidate.get(c.index, {}).get("snapped")) if _walking_candidate else None,
                        "nearestExistingRoadNetworkDistanceMeters": _walking_candidate.get(c.index, {}).get("nearestExistingRoadDistanceMeters") if _walking_candidate else None,
                    },
                }
            )
        cand_warnings = []
        optimized_methods = {"MCLP_CP_SAT", "ROAD_MULTI_OBJECTIVE_CP_SAT"}
        if ws.selection_method not in optimized_methods:
            cand_warnings.append("组合优化未得到可行解：图层中的 rank 仅为单点评分排序，不代表组合最优")
        if ws.selection_method == "ROAD_MULTI_OBJECTIVE_CP_SAT":
            cand_warnings.append("主推荐来自真实步行路网多目标模型；候选为道路边采样的潜在空间位置，不是可建设用地")
        if mock_note:
            cand_warnings.append(mock_note)
        layers.append(
            _layer(
                layer_id="candidates",
                layer_type="candidate",
                title="候选点（单点评分与多目标选中标记）",
                source="DERIVED",
                features=candidate_features,
                quality_status="GOOD",
                warnings=cand_warnings,
                data_mode=mode,
                extra={
                    "selectionMethod": ws.selection_method,
                    "singlePointRankingOnly": ws.selection_method not in optimized_methods,
                },
            )
        )

    # ---------------------------------------------- candidate service areas
    if coverage is not None and ws.candidate_result is not None and ws.optimization is not None and ws.optimization.has_solution:
        selected = [c for c in ws.candidate_result.candidates if c.selectedByOptimization]
        selected.sort(key=lambda c: c.optimizationGroupRank or 0)
        area_features: list[dict[str, Any]] = []
        for c in selected:
            buffer_metric = Point(c.x, c.y).buffer(coverage.threshold_meters, quad_segs=16).intersection(coverage.region_metric)
            if buffer_metric.is_empty:
                continue
            buffer_wgs = unproject_from_metric(buffer_metric, coverage.metric_epsg)
            area_features.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(buffer_wgs),
                    "properties": {
                        "candidateId": c.candidateId,
                        "optimizationRank": c.optimizationGroupRank,
                        "selectedByOptimization": True,
                        "thresholdMeters": coverage.threshold_meters,
                        "distanceType": "EUCLIDEAN",
                    },
                }
            )
        layers.append(
            _layer(
                layer_id="candidate_service_areas",
                layer_type="candidate_service_area",
                title="推荐候选点欧氏服务范围示意（非步行路网）",
                source="DERIVED",
                features=area_features,
                quality_status="GOOD",
                warnings=["仅为选中候选点的欧氏服务范围示意，不代表真实道路可达范围；步行路网覆盖率与出行距离请看 walkingAccessibility"] + ([mock_note] if mock_note else []),
                data_mode=mode,
                extra={"selectionMethod": ws.selection_method, "thresholdMeters": coverage.threshold_meters},
            )
        )

    return layers


def _coverage_geoms_wgs84(coverage) -> tuple[BaseGeometry, BaseGeometry]:
    cov = coverage.coverage_metric
    unc = coverage.uncovered_metric
    cov_wgs = unproject_from_metric(cov, coverage.metric_epsg) if not cov.is_empty else cov
    unc_wgs = unproject_from_metric(unc, coverage.metric_epsg) if not unc.is_empty else unc
    return cov_wgs, unc_wgs


__all__ = ["build_layers"]
