"""候选点生成、硬约束过滤与单点评分（通用框架，不包含药店专属权重）。

行业权重由 applications/<industry>/config.json 提供并随结果记录版本。
某个评分维度数据缺失时，该维度标记为不可用，有效维度权重重新归一化，不得把缺失值当 0。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from pyproj import Transformer
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from app.spatial.demand.proxy import DemandPoint


@dataclass
class Candidate:
    index: int
    candidateId: str
    x: float
    y: float
    lng: float
    lat: float
    score: float
    rank: int
    components: dict[str, dict] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    estimatedNewDemandWeight: float = 0.0
    estimatedNewDemandPoints: int = 0
    nearbyDemandWeight: float = 0.0
    nearestExistingDistanceMeters: float | None = None
    roadDistanceMeters: float | None = None
    selectedByOptimization: bool = False
    optimizationGroupRank: int | None = None
    generationSource: str = "UNCOVERED_AREA_GRID"
    locationNature: str = "POTENTIAL_SPATIAL_CANDIDATE_NOT_BUILDABLE"

    def api_item(self) -> dict:
        return {
            "candidateId": self.candidateId,
            "candidateIndex": self.index,
            "longitude": round(self.lng, 7),
            "latitude": round(self.lat, 7),
            "coordinateSystem": "WGS84",
            "score": round(self.score, 6),
            "rank": self.rank,
            "singlePointRank": self.rank,
            "selectionGroup": "MCLP" if self.selectedByOptimization else "NOT_SELECTED",
            "selectedByOptimization": self.selectedByOptimization,
            "optimizationRank": self.optimizationGroupRank,
            "scoreBreakdown": self.components,
            "estimatedNewDemandWeight": round(self.estimatedNewDemandWeight, 6),
            "estimatedNewDemandPoints": self.estimatedNewDemandPoints,
            "nearestExistingDistanceMeters": (round(self.nearestExistingDistanceMeters, 2) if self.nearestExistingDistanceMeters is not None else None),
            "roadDistanceMeters": round(self.roadDistanceMeters, 2) if self.roadDistanceMeters is not None else None,
            "reasons": list(self.reasons),
            "limitations": list(self.limitations),
            "generationSource": self.generationSource,
            "locationNature": self.locationNature,
        }


@dataclass
class CandidateGenerationResult:
    candidates: list[Candidate]
    weights_original: dict[str, float]
    weights_applied: dict[str, float]
    unavailable_dimensions: list[str]
    warnings: list[str]
    totalDemandWeight: float
    totalUncoveredWeight: float
    baselineCoveredWeight: float
    baselineCoverageRatio: float
    baselineCoveredPoints: int
    spacingUsedMeters: float
    scoringVersion: str
    hardConstraints: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)


def _existing_metric(existing_lnglat, epsg: int) -> np.ndarray:
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    rows = []
    for lng, lat in existing_lnglat:
        x, y = tr.transform(float(lng), float(lat))
        rows.append((x, y))
    return np.array(rows, dtype=float) if rows else np.empty((0, 2), dtype=float)


def _covered_mask(points: np.ndarray, sources: np.ndarray, threshold: float) -> np.ndarray:
    if len(points) == 0 or len(sources) == 0:
        return np.zeros(len(points), dtype=bool)
    mask = np.zeros(len(points), dtype=bool)
    radius_sq = threshold * threshold
    for i in range(0, len(points), 500):
        chunk = points[i : i + 500]
        diff = chunk[:, None, :] - sources[None, :, :]
        dist_sq = np.sum(diff * diff, axis=2)
        mask[i : i + 500] = np.any(dist_sq <= radius_sq, axis=1)
    return mask


def _grid_candidates(geometry: BaseGeometry, spacing: float) -> tuple[list[Point], int, int]:
    minx, miny, maxx, maxy = geometry.bounds
    pts: list[Point] = []
    raw_count = 0
    outside_count = 0
    y = miny + spacing / 2.0
    while y <= maxy:
        x = minx + spacing / 2.0
        while x <= maxx:
            raw_count += 1
            p = Point(x, y)
            if geometry.covers(p):
                pts.append(p)
            else:
                outside_count += 1
            x += spacing
        y += spacing
    return pts, raw_count, outside_count


def generate_candidates(
    *,
    uncovered_metric: BaseGeometry,
    epsg: int,
    existing_lnglat: list[tuple[float, float]],
    demand_points: list[DemandPoint],
    threshold_meters: float,
    grid_spacing_meters: float,
    max_candidates: int,
    min_distance_to_existing_meters: float,
    water_exclusion_buffer_meters: float,
    water_metric: BaseGeometry | None,
    roads_metric: BaseGeometry | None,
    scoring_weights: dict[str, float],
    scoring_version: str,
    road_score_decay_meters: float,
    facility_label: str,
    limitations_common: list[str],
    region_metric: BaseGeometry | None = None,
    road_candidate_points_metric: list[tuple[float, float]] | None = None,
    check_cancel: Callable[[], None] | None = None,
) -> CandidateGenerationResult:
    weights_original = {k: float(v) for k, v in scoring_weights.items()}
    warnings: list[str] = []
    existing_xy = _existing_metric(existing_lnglat, epsg)
    tr_inv = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)

    # 1) 候选点：未覆盖区域内的规则网格，排除水域缓冲与紧邻既有设施的位置
    water_exclusion = None
    if water_metric is not None and not water_metric.is_empty and water_exclusion_buffer_meters > 0:
        water_exclusion = water_metric.buffer(water_exclusion_buffer_meters)
    uncovered_area = float(uncovered_metric.area) if not uncovered_metric.is_empty else 0.0
    reason_counts = {
        "OUTSIDE_REGION": 0,
        "TOO_CLOSE_TO_EXISTING_FACILITY": 0,
        "INVALID_GEOMETRY": 0,
        "INVALID_COORDINATES": 0,
        "DUPLICATE_CANDIDATE": 0,
        "NO_DEMAND_COVERAGE": 0,
        "BUSINESS_CONSTRAINT": 0,
        "WATER_EXCLUSION": 0,
    }
    road_seed_points = [
        Point(float(x), float(y))
        for x, y in (road_candidate_points_metric or [])
        if math.isfinite(float(x)) and math.isfinite(float(y))
    ]
    use_road_seeds = len(road_seed_points) > 0
    raw_generation_executed = use_road_seeds or uncovered_area > 0
    raw_count = 0
    after_region_count: int | None = 0 if raw_generation_executed else None
    after_constraint_count: int | None = 0 if raw_generation_executed else None
    after_dedup_count: int | None = 0 if raw_generation_executed else None
    after_geometry_count: int | None = 0 if raw_generation_executed else None
    fallback_used = False
    # 自适应起点：未覆盖区很小时自动加密（不低于 40m），点过多时再逐步放大到不超过上限
    adaptive_spacing = math.sqrt(uncovered_area / max(1, max_candidates)) * 0.95
    spacing = min(float(grid_spacing_meters), max(40.0, adaptive_spacing))
    if spacing <= 0:
        spacing = 500.0
    selected_points: list[Point] = []
    point_sources: dict[tuple[float, float], str] = {}

    def collect(candidate_points: list[Point]) -> list[Point]:
        kept: list[Point] = []
        for p in candidate_points:
            if p is None:
                reason_counts["INVALID_GEOMETRY"] += 1
                continue
            try:
                px, py = float(p.x), float(p.y)
            except Exception:  # noqa: BLE001 - 无效几何/空点
                reason_counts["INVALID_GEOMETRY"] += 1
                continue
            if not math.isfinite(px) or not math.isfinite(py):
                reason_counts["INVALID_COORDINATES"] += 1
                continue
            if p.is_empty or not p.is_valid:
                reason_counts["INVALID_GEOMETRY"] += 1
                continue
            if water_exclusion is not None and water_exclusion.covers(p):
                reason_counts["WATER_EXCLUSION"] += 1
                continue
            if len(existing_xy) > 0:
                dist = float(np.sqrt(np.min(np.sum((existing_xy - np.array([p.x, p.y])) ** 2, axis=1))))
                if dist < min_distance_to_existing_meters:
                    reason_counts["TOO_CLOSE_TO_EXISTING_FACILITY"] += 1
                    continue
            kept.append(p)
        return kept

    if uncovered_area > 0 and not use_road_seeds:
        for _ in range(30):
            grid, raw_attempt_count, outside_count = _grid_candidates(uncovered_metric, spacing)
            raw_count = raw_attempt_count
            reason_counts["OUTSIDE_REGION"] = outside_count
            after_region_count = len(grid)
            selected_points = collect(grid)
            if len(selected_points) <= max_candidates:
                break
            spacing *= 1.12
        if len(selected_points) > max_candidates:
            reason_counts["BUSINESS_CONSTRAINT"] += len(selected_points) - max_candidates
            selected_points = selected_points[:max_candidates]
            warnings.append(f"候选网格点数超过上限 {max_candidates}，已按确定性顺序截断")
        after_constraint_count = len(selected_points)
        if not selected_points:
            # 兜底：取最大未覆盖多边形的内部代表点（仍执行硬约束）
            candidates_polys: list[BaseGeometry] = []
            if uncovered_metric.geom_type in ("Polygon", "MultiPolygon"):
                parts = [uncovered_metric] if uncovered_metric.geom_type == "Polygon" else list(uncovered_metric.geoms)
                candidates_polys = sorted(parts, key=lambda g: g.area, reverse=True)
            for poly in candidates_polys[:3]:
                search_geom = poly.difference(water_exclusion) if water_exclusion is not None else poly
                if search_geom.is_empty:
                    continue
                rp = search_geom.representative_point()
                fallback_used = True
                raw_count += 1
                after_region_count += 1
                if collect([rp]):
                    selected_points.append(rp)
                    point_sources[(round(float(rp.x), 6), round(float(rp.y), 6))] = "UNCOVERED_AREA_REPRESENTATIVE_POINT"
            after_constraint_count = len(selected_points)
            if selected_points:
                warnings.append("规则网格在硬约束下无有效候选，已使用未覆盖区域内部代表点作为候选")
    if use_road_seeds:
        # 道路优先候选生成：只使用真实步行道路边采样点；绝不由坐标/距离阈值编造道路位置。
        raw_count += len(road_seed_points)
        region_for_filter = region_metric if region_metric is not None and not region_metric.is_empty else uncovered_metric
        inside: list[Point] = []
        for p in road_seed_points:
            if region_for_filter is not None and not region_for_filter.is_empty and not region_for_filter.covers(p):
                reason_counts["OUTSIDE_REGION"] += 1
                continue
            inside.append(p)
        after_region_count = (after_region_count or 0) + len(inside)
        road_kept = collect(inside)
        for p in road_kept:
            point_sources[(round(float(p.x), 6), round(float(p.y), 6))] = "ROAD_NETWORK_EDGE_SAMPLE"
        selected_points.extend(road_kept)
        if len(selected_points) > max_candidates:
            reason_counts["BUSINESS_CONSTRAINT"] += len(selected_points) - max_candidates
            selected_points = selected_points[:max_candidates]
            warnings.append(f"路网采样候选点超过上限 {max_candidates}，已按确定性顺序截断")
        after_constraint_count = len(selected_points)
        if not selected_points:
            warnings.append("真实步行道路边采样候选全部被水体/既有设施间距/区域边界过滤；未伪造候选点")
    deduped_points: list[Point] = []
    if raw_generation_executed:
        seen_points: set[tuple[float, float]] = set()
        for p in selected_points:
            key = (round(float(p.x), 6), round(float(p.y), 6))
            if key in seen_points:
                reason_counts["DUPLICATE_CANDIDATE"] += 1
                continue
            seen_points.add(key)
            deduped_points.append(p)
        after_dedup_count = len(deduped_points)
    geometry_points: list[tuple[Point, float, float]] = []
    if raw_generation_executed:
        for p in deduped_points:
            try:
                x, y = float(p.x), float(p.y)
                if not (math.isfinite(x) and math.isfinite(y)):
                    reason_counts["INVALID_COORDINATES"] += 1
                    continue
                lng, lat = tr_inv.transform(x, y)
                lng, lat = float(lng), float(lat)
                if not (math.isfinite(lng) and math.isfinite(lat)) or not (-180 <= lng <= 180 and -90 <= lat <= 90):
                    reason_counts["INVALID_COORDINATES"] += 1
                    continue
            except Exception:  # noqa: BLE001 - 异常坐标计入诊断而不是静默丢弃
                reason_counts["INVALID_COORDINATES"] += 1
                continue
            geometry_points.append((p, lng, lat))
        after_geometry_count = len(geometry_points)
    if not selected_points:
        if not raw_generation_executed:
            warnings.append("未生成候选点：现状面积覆盖率已达100%，未覆盖区面积为0（候选点仅在未覆盖区生成）")
        elif use_road_seeds:
            warnings.append("路网优先候选生成未得到满足硬约束的潜在候选位置")
        else:
            warnings.append("未生成任何满足硬约束的候选点（未覆盖区候选网格全部被水体/最小间距等业务约束排除）")

    # 2) 需求与既有覆盖基线
    demand_np = np.array([(d.x, d.y) for d in demand_points], dtype=float) if demand_points else np.empty((0, 2))
    demand_w = np.array([d.weight for d in demand_points], dtype=float) if demand_points else np.empty(0)
    total_weight = float(np.sum(demand_w)) if len(demand_w) else 0.0
    baseline_mask = _covered_mask(demand_np, existing_xy, threshold_meters) if len(demand_np) else np.zeros(0, dtype=bool)
    baseline_weight = float(np.sum(demand_w[baseline_mask])) if len(demand_np) else 0.0
    uncovered_mask = ~baseline_mask if len(demand_np) else np.zeros(0, dtype=bool)
    total_uncovered_weight = float(np.sum(demand_w[uncovered_mask])) if len(demand_np) else 0.0

    candidates_raw: list[Candidate] = []
    road_available = roads_metric is not None and not roads_metric.is_empty
    for i, (p, lng, lat) in enumerate(geometry_points):
        if check_cancel is not None and i % 10 == 0:
            check_cancel()
        cand = Candidate(
            index=i,
            candidateId=f"cand_{i + 1:03d}",
            x=float(p.x),
            y=float(p.y),
            lng=0.0,
            lat=0.0,
            score=0.0,
            rank=0,
            generationSource=point_sources.get((round(float(p.x), 6), round(float(p.y), 6)), "UNCOVERED_AREA_GRID"),
        )
        cand.lng, cand.lat = lng, lat
        if len(demand_np):
            dist = np.sqrt(np.sum((demand_np - np.array([p.x, p.y])) ** 2, axis=1))
            within = dist <= threshold_meters
            cand.nearbyDemandWeight = float(np.sum(demand_w[within]))
            new_mask = within & uncovered_mask
            cand.estimatedNewDemandWeight = float(np.sum(demand_w[new_mask]))
            cand.estimatedNewDemandPoints = int(np.sum(new_mask))
        if len(existing_xy):
            d_existing = float(np.sqrt(np.min(np.sum((existing_xy - np.array([p.x, p.y])) ** 2, axis=1))))
            cand.nearestExistingDistanceMeters = d_existing
            gap_raw = min(1.0, d_existing / (2.0 * threshold_meters))
        else:
            gap_raw = 1.0
        if road_available and roads_metric is not None:
            road_dist = float(roads_metric.distance(p))
            cand.roadDistanceMeters = road_dist
            road_raw = math.exp(-road_dist / max(1.0, road_score_decay_meters))
        else:
            road_raw = None
        cand._raw_dimensions = {  # type: ignore[attr-defined]
            "demandDensity": cand.nearbyDemandWeight,
            "coverageGap": gap_raw,
            "roadAccessibility": road_raw,
        }
        candidates_raw.append(cand)

    # 3) 归一化与维度可用性处理
    dims = ["demandDensity", "coverageGap", "roadAccessibility"]
    max_demand_raw = max((c._raw_dimensions["demandDensity"] for c in candidates_raw), default=0.0)  # type: ignore[attr-defined]
    unavailable: list[str] = []
    if not road_available:
        unavailable.append("roadAccessibility")
    if max_demand_raw <= 0:
        unavailable.append("demandDensity")
    available_dims = [d for d in dims if d not in unavailable and d in weights_original]
    weight_sum = sum(max(0.0, weights_original[d]) for d in available_dims)
    weights_applied = {d: round(weights_original[d] / weight_sum, 6) for d in available_dims} if weight_sum > 0 else {}

    total_uncovered = total_uncovered_weight
    for cand in candidates_raw:
        raw_dims: dict = cand._raw_dimensions  # type: ignore[attr-defined]
        breakdown: dict[str, dict] = {}
        score = 0.0
        for dim in dims:
            raw_val = raw_dims.get(dim)
            weight_original = weights_original.get(dim, 0.0)
            available = dim in available_dims and raw_val is not None
            if dim == "demandDensity":
                normalized = (raw_val / max_demand_raw) if (available and max_demand_raw > 0) else None
                unit = "代理需求权重"
            else:
                normalized = float(raw_val) if available else None
                unit = "归一化指数" if dim == "coverageGap" else "指数(0-1)"
            applied_weight = weights_applied.get(dim, 0.0) if available else 0.0
            weighted = (normalized or 0.0) * applied_weight if available else 0.0
            if available:
                score += weighted
            breakdown[dim] = {
                "raw": round(float(raw_val), 6) if raw_val is not None else None,
                "normalized": round(float(normalized), 6) if normalized is not None else None,
                "weightOriginal": round(weight_original, 6),
                "weightApplied": round(applied_weight, 6),
                "weighted": round(weighted, 6),
                "available": available,
                "unit": unit,
            }
        cand.score = round(max(0.0, min(1.0, score)), 6)
        cand.components = breakdown
        reasons = ["位于现有服务覆盖的未覆盖区域"]
        if total_uncovered > 0:
            share = min(1.0, cand.estimatedNewDemandWeight / total_uncovered)
            reasons.append(f"若在此新增1家{facility_label}，服务半径内可新增覆盖代理需求权重 {cand.estimatedNewDemandWeight:.2f}（约占未覆盖代理需求权重 {share:.1%}）")
        if cand.nearestExistingDistanceMeters is not None:
            reasons.append(f"距最近既有{facility_label}约 {cand.nearestExistingDistanceMeters:.0f} 米")
        if cand.roadDistanceMeters is not None:
            reasons.append(f"距最近道路约 {cand.roadDistanceMeters:.0f} 米")
        if breakdown["demandDensity"]["available"] and breakdown["demandDensity"]["normalized"] is not None:
            if breakdown["demandDensity"]["normalized"] >= 0.6:
                reasons.append("周边代理需求密度在候选点中处于较高水平")
        cand.reasons = reasons
        limitations = list(limitations_common)
        if "roadAccessibility" in unavailable:
            limitations.append("缺少道路数据，道路可达性维度不可用，已对有效维度重新归一化")
        if "demandDensity" in unavailable:
            limitations.append("服务半径内无代理需求网格点，需求密度维度不可用")
        cand.limitations = limitations

    # 4) 单点评分排序（注意：这不是组合优化结果）
    ordered = sorted(candidates_raw, key=lambda c: (-c.score, c.index))
    for rank, cand in enumerate(ordered, start=1):
        cand.rank = rank
    if "roadAccessibility" in unavailable:
        warnings.append("道路数据不可用：roadAccessibility 维度已剔除，其余维度权重重新归一化")
    if "demandDensity" in unavailable and candidates_raw:
        warnings.append("所有候选点服务半径内均无代理需求网格点：demandDensity 维度不可用并已重新归一化")
    if candidates_raw:
        top_ids = [c.candidateId for c in ordered[: min(3, len(ordered))]]
        warnings_note = f"单点评分前三（仅排序，不代表组合最优）：{', '.join(top_ids)}"
        # 该说明保存在结果中，不作为警告混淆
        del warnings_note

    counts: dict[str, int | None] = {
        "rawCandidateCount": raw_count if raw_generation_executed else None,
        "afterRegionFilterCount": after_region_count,
        "afterConstraintFilterCount": after_constraint_count,
        "afterDeduplicationCount": after_dedup_count,
        "afterGeometryValidationCount": after_geometry_count,
        "finalCandidateCount": len(candidates_raw),
        "mclpInputCandidateCount": None,
        "mclpSelectedCount": None,
    }
    stage_reason = None if raw_generation_executed else "NO_UNCOVERED_AREA"
    audit = {
        **counts,
        "counts": dict(counts),
        "filterReasonCounts": dict(reason_counts),
        "filterReasons": dict(reason_counts),
        "fallbackUsed": fallback_used,
        "candidateGenerationMode": "ROAD_NETWORK_EDGE_SAMPLE" if use_road_seeds else "UNCOVERED_AREA_GRID",
        "stages": [
            {"stage": "RAW_GENERATION", "executed": raw_generation_executed, "count": counts["rawCandidateCount"], "reason": stage_reason},
            {"stage": "REGION_FILTER", "executed": raw_generation_executed, "count": after_region_count, "reason": stage_reason},
            {"stage": "CONSTRAINT_FILTER", "executed": raw_generation_executed, "count": after_constraint_count, "reason": stage_reason},
            {"stage": "DEDUPLICATION", "executed": raw_generation_executed, "count": after_dedup_count, "reason": stage_reason},
            {"stage": "GEOMETRY_VALIDATION", "executed": raw_generation_executed, "count": after_geometry_count, "reason": stage_reason},
            {"stage": "FINAL_CANDIDATES", "executed": True, "count": len(candidates_raw), "reason": None},
            {"stage": "MCLP_INPUT", "executed": False, "count": None, "reason": "PENDING_OPTIMIZATION_STAGE"},
            {"stage": "MCLP_SELECTION", "executed": False, "count": None, "reason": "PENDING_OPTIMIZATION_STAGE"},
        ],
        "notes": "None 表示该阶段未执行（见 stages.executed）；0 表示已执行但结果为零。",
    }
    return CandidateGenerationResult(
        candidates=ordered,
        weights_original=weights_original,
        weights_applied=weights_applied,
        unavailable_dimensions=unavailable,
        warnings=warnings,
        totalDemandWeight=round(total_weight, 6),
        totalUncoveredWeight=round(total_uncovered, 6),
        baselineCoveredWeight=round(baseline_weight, 6),
        baselineCoverageRatio=round(baseline_weight / total_weight, 6) if total_weight > 0 else 0.0,
        baselineCoveredPoints=int(np.sum(baseline_mask)) if len(baseline_mask) else 0,
        spacingUsedMeters=float(spacing),
        scoringVersion=scoring_version,
        hardConstraints={
            "insideUncoveredArea": True,
            "excludedWaterBufferMeters": water_exclusion_buffer_meters,
            "minDistanceToExistingMeters": min_distance_to_existing_meters,
            "maxCandidates": max_candidates,
            "candidateGridMetersRequested": grid_spacing_meters,
            "candidateGridMetersUsed": round(float(spacing), 2),
        },
        audit=audit,
    )
