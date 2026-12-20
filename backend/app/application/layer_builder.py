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


def build_layers(ws, *, effective_mode: str) -> list[dict[str, Any]]:
    layers: list[dict[str, Any]] = []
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
                title="现有药店 POI",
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

    # ----------------------------------------------------------- demand proxy
    demand = ws.demand_grid
    if demand is not None:
        from shapely.geometry import Point as ShapelyPoint

        demand_features: list[dict[str, Any]] = []
        for point in demand.points:
            covered = bool(coverage is not None and coverage.coverage_metric.covers(ShapelyPoint(point.x, point.y)))
            demand_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(point.lng, 7), round(point.lat, 7)]},
                    "properties": {
                        "demandId": point.demandId,
                        "weight": point.weight,
                        "anchorCount": point.anchor_count,
                        "coveredByExisting": covered,
                        "basis": demand.basis,
                    },
                }
            )
        demand_warnings = list(demand.warnings) + ["需求代理网格仅用于相对需求强弱估计，不是真实人口数据，不得表述为真实人口覆盖率"]
        layers.append(
            _layer(
                layer_id="demand_proxy",
                layer_type="demand_proxy",
                title="需求代理网格（非人口数据）",
                source=demand.basis,
                features=demand_features,
                quality_status="DEGRADED" if (demand.basis == "UNIFORM_GRID" or mode == "MOCK") else "GOOD",
                warnings=demand_warnings,
                data_mode=mode,
                extra={
                    "isProxy": True,
                    "basis": demand.basis,
                    "basisLabel": demand.basis_label,
                    "spacingMeters": round(demand.spacing_meters, 2),
                    "totalWeight": demand.total_weight,
                    "anchorCount": demand.anchor_count,
                },
            )
        )

    # ------------------------------------------------ walking network layers
    walking = ws.walking_access or {}
    if walking.get("available") and demand is not None:
        records = walking.get("demandRecords") or []
        blind_features: list[dict[str, Any]] = []
        after_features: list[dict[str, Any]] = []
        after_distances = (walking.get("selectedEvaluation") or {}).get("afterDistancesMeters") or []
        after_masks = (walking.get("selectedEvaluation") or {}).get("afterCoveredMask") or []
        for rec in records:
            idx = int(rec.get("demandIndex", -1))
            if not (0 <= idx < len(demand.points)):
                continue
            point = demand.points[idx]
            geometry = {"type": "Point", "coordinates": [round(point.lng, 7), round(point.lat, 7)]}
            base_props = {
                "demandId": point.demandId,
                "weight": point.weight,
                "baselineDistanceMeters": rec.get("baselineDistanceMeters"),
                "baselineCovered": bool(rec.get("baselineCovered")),
                "snapped": bool(rec.get("snapped")),
                "reason": rec.get("reason"),
            }
            if rec.get("blindSpot"):
                blind_features.append({"type": "Feature", "geometry": geometry, "properties": {**base_props, "layerRole": "walking_blind_spot"}})
            after_features.append(
                {
                    "type": "Feature",
                    "geometry": geometry,
                    "properties": {
                        **base_props,
                        "afterDistanceMeters": after_distances[idx] if idx < len(after_distances) else None,
                        "afterCovered": bool(after_masks[idx]) if idx < len(after_masks) else None,
                        "newlyCovered": bool(after_masks[idx] and not rec.get("baselineCovered")) if idx < len(after_masks) else False,
                    },
                }
            )
        walk_warnings = list(walking.get("warnings") or []) + ["步行路网服务基于 OSM 道路图边吸附与固定步速距离估算，不是真实人口、实时导航或官方服务范围"]
        layers.append(
            _layer(
                layer_id="walking_blind_spots",
                layer_type="walking_blind_spots",
                title="步行路网服务盲区（需求代理权重）",
                source="WALKING_NETWORK",
                features=blind_features,
                quality_status=str(walking.get("status") or "DEGRADED"),
                warnings=walk_warnings,
                data_mode=mode,
                extra={
                    "isProxy": True,
                    "notPopulation": True,
                    "thresholdMeters": walking.get("thresholdMeters"),
                    "count": len(blind_features),
                    "note": "仅表示既有药店在真实步行路网阈值内不可达的正权重需求代理点；不是真实人口盲区",
                },
            )
        )
        if after_features:
            layers.append(
                _layer(
                    layer_id="walking_after_coverage",
                    layer_type="walking_after_coverage",
                    title="新增后步行路网覆盖（需求代理点）",
                    source="WALKING_NETWORK",
                    features=after_features,
                    quality_status=str(walking.get("status") or "DEGRADED"),
                    warnings=walk_warnings,
                    data_mode=mode,
                    extra={
                        "isProxy": True,
                        "notPopulation": True,
                        "thresholdMeters": walking.get("thresholdMeters"),
                        "baselineCoveredCount": sum(1 for rec in records if rec.get("baselineCovered")),
                        "afterCoveredCount": sum(1 for rec in records if rec.get("baselineCovered") or rec.get("afterCovered")),
                    },
                )
            )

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
