"""步行方案评价指标与候选点种子生成。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from shapely.geometry import Point

from app.spatial.accessibility.walking_model import WalkNetwork


def evaluate_walking_selection(matrix: dict[str, Any], selected_indices: list[int]) -> dict[str, Any]:
    """对给定候选索引，计算路网覆盖/平均距离/最差距离/重叠/分散性指标（确定性的输入—输出）。"""
    weights = np.asarray(matrix.get("weights") or [], dtype=float)
    baseline = matrix.get("baselineDistancesMeters") or []
    cd = matrix.get("candidateDistancesMeters") or []
    cc = matrix.get("candidateCandidateDistancesMeters") or []
    threshold = float(matrix.get("thresholdMeters") or 0.0)
    selected = sorted({int(j) for j in selected_indices if 0 <= int(j) < int(matrix.get("candidateCount") or 0)})
    n = len(weights)
    after: list[float | None] = []
    for i in range(n):
        vals: list[float] = []
        if i < len(baseline) and baseline[i] is not None:
            vals.append(float(baseline[i]))
        for j in selected:
            if i < len(cd) and j < len(cd[i]) and cd[i][j] is not None:
                vals.append(float(cd[i][j]))
        after.append(min(vals) if vals else None)
    baseline_cover = [i for i in range(n) if i < len(baseline) and baseline[i] is not None and float(baseline[i]) <= threshold]
    after_cover = [i for i in range(n) if after[i] is not None and float(after[i]) <= threshold]
    baseline_weight = float(sum(float(weights[i]) for i in baseline_cover if i < len(weights)))
    after_weight = float(sum(float(weights[i]) for i in after_cover if i < len(weights)))
    total = float(sum(weights)) if len(weights) else 0.0
    added_weight = float(sum(float(weights[i]) for i in after_cover if i not in baseline_cover and i < len(weights)))

    def mean_worst(values: list[float | None], only_valid: bool = True) -> tuple[float | None, float | None, float | None]:
        vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
        if not vals:
            return None, None, None
        return float(np.mean(vals)), float(np.max(vals)), float(np.percentile(vals, 90))

    common_indices = [i for i in range(len(weights)) if i < len(baseline) and baseline[i] is not None and after[i] is not None]
    newly_reachable = [i for i in range(len(weights)) if (i >= len(baseline) or baseline[i] is None) and after[i] is not None]
    b_mean, b_worst, b_p90 = mean_worst([baseline[i] if i < len(baseline) else None for i in common_indices])
    a_mean, a_worst, a_p90 = mean_worst([after[i] if i < len(after) else None for i in common_indices])

    # 新旧服务重叠：新增选中候选覆盖的权重中，已被既有设施覆盖的比例。
    new_cover_weight = 0.0
    overlap_weight = 0.0
    for i in range(n):
        if any(i < len(cd) and j < len(cd[i]) and cd[i][j] is not None and float(cd[i][j]) <= threshold for j in selected):
            w = float(weights[i]) if i < len(weights) else 0.0
            new_cover_weight += w
            if i in baseline_cover:
                overlap_weight += w
    overlap_ratio = overlap_weight / new_cover_weight if new_cover_weight > 0 else (0.0 if selected else None)

    # 需求集合 Jaccard 重叠（不是硬距离阈值）与选中候选之间的路网距离。
    pair_overlaps: list[float] = []
    pair_road_distances: list[float] = []
    pair_road_distance_total = 0
    for a_pos in range(len(selected)):
        for b_pos in range(a_pos + 1, len(selected)):
            ja, jb = selected[a_pos], selected[b_pos]
            sa = {i for i in range(n) if i < len(cd) and ja < len(cd[i]) and cd[i][ja] is not None and float(cd[i][ja]) <= threshold}
            sb = {i for i in range(n) if i < len(cd) and jb < len(cd[i]) and cd[i][jb] is not None and float(cd[i][jb]) <= threshold}
            union = sa | sb
            if union:
                pair_overlaps.append(len(sa & sb) / len(union))
            d = cc[ja][jb] if ja < len(cc) and jb < len(cc[ja]) else None
            pair_road_distance_total += 1
            if d is not None:
                pair_road_distances.append(float(d))

    per_candidate: list[dict[str, Any]] = []
    for j in selected:
        covered_j = {
            i for i in range(n)
            if i < len(cd) and j < len(cd[i]) and cd[i][j] is not None and float(cd[i][j]) <= threshold
        }
        covered_others = {
            i for i in range(n)
            if any(other != j and i < len(cd) and other < len(cd[i]) and cd[i][other] is not None and float(cd[i][other]) <= threshold for other in selected)
        }
        marginal_indices = sorted(i for i in covered_j if i not in baseline_cover and i not in covered_others)
        assigned_indices: list[int] = []
        for i in range(n):
            if i not in covered_j:
                continue
            d_j = float(cd[i][j])  # type: ignore[arg-type]
            other_best = [float(baseline[i])] if i < len(baseline) and baseline[i] is not None else []
            for other in selected:
                if other != j and i < len(cd) and other < len(cd[i]) and cd[i][other] is not None:
                    other_best.append(float(cd[i][other]))
            if not other_best or d_j <= min(other_best) + 1e-9:
                assigned_indices.append(i)
        pair_rows: list[dict[str, Any]] = []
        for other in selected:
            if other == j:
                continue
            d_other = cc[j][other] if j < len(cc) and other < len(cc[j]) else None
            covered_other = {
                i for i in range(n)
                if i < len(cd) and other < len(cd[i]) and cd[i][other] is not None and float(cd[i][other]) <= threshold
            }
            union = covered_j | covered_other
            overlap = len(covered_j & covered_other) / len(union) if union else None
            pair_rows.append(
                {
                    "otherCandidateIndex": other,
                    "roadDistanceMeters": round(float(d_other), 3) if d_other is not None else None,
                    "roadDistanceStatus": "AVAILABLE" if d_other is not None else "UNREACHABLE_AFTER_COMPONENT_BRIDGE",
                    "demandCoverageJaccard": round(float(overlap), 6) if overlap is not None else None,
                }
            )
        per_candidate.append(
            {
                "candidateIndex": j,
                "standaloneCoverWeight": round(sum(float(weights[i]) for i in covered_j), 6),
                "marginalCoveredWeightGivenOtherSelected": round(sum(float(weights[i]) for i in marginal_indices), 6),
                "marginalNewDemandCountGivenOtherSelected": len(marginal_indices),
                "marginalDemandIndices": marginal_indices,
                "nearestAssignedDemandIndices": assigned_indices,
                "nearestAssignedWeight": round(sum(float(weights[i]) for i in assigned_indices), 6),
                "overlapWithExistingWeight": round(sum(float(weights[i]) for i in covered_j if i in baseline_cover), 6),
                "otherSelected": pair_rows,
            }
        )
    return {
        "selectedIndices": selected,
        "selectedCount": len(selected),
        "baselineCoveredWeight": round(baseline_weight, 6),
        "afterCoveredWeight": round(after_weight, 6),
        "addedCoveredWeight": round(added_weight, 6),
        "baselineCoverageRatio": round(baseline_weight / total, 6) if total > 0 else 0.0,
        "afterCoverageRatio": round(after_weight / total, 6) if total > 0 else 0.0,
        "coverageImprovement": round((after_weight - baseline_weight) / total, 6) if total > 0 else 0.0,
        "baselineMeanTravelMeters": round(b_mean, 3) if b_mean is not None else None,
        "afterMeanTravelMeters": round(a_mean, 3) if a_mean is not None else None,
        "meanTravelImprovementMeters": round(b_mean - a_mean, 3) if b_mean is not None and a_mean is not None else None,
        "baselineWorstTravelMeters": round(b_worst, 3) if b_worst is not None else None,
        "afterWorstTravelMeters": round(a_worst, 3) if a_worst is not None else None,
        "worstTravelImprovementMeters": round(b_worst - a_worst, 3) if b_worst is not None and a_worst is not None else None,
        "baselineP90TravelMeters": round(b_p90, 3) if b_p90 is not None else None,
        "afterP90TravelMeters": round(a_p90, 3) if a_p90 is not None else None,
        "travelComparableDemandCount": len(common_indices),
        "newlyReachableDemandCount": len(newly_reachable),
        "newlyReachableWeight": round(sum(float(weights[i]) for i in newly_reachable), 6),
        "travelComparisonNote": "均值/最差出行距离仅在基线可计算且新增后仍可计算的需求交集上比较；原先不可达、新增后首次可达的需求单独计入 newlyReachable，不混入改善均值。",
        "newServiceWeight": round(new_cover_weight, 6),
        "overlapWithExistingWeight": round(overlap_weight, 6),
        "overlapWithExistingRatio": round(overlap_ratio, 6) if overlap_ratio is not None else None,
        "pairwiseDemandOverlapJaccardMean": round(float(np.mean(pair_overlaps)), 6) if pair_overlaps else None,
        "pairwiseRoadDistanceMetersMean": round(float(np.mean(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistanceMetersMin": round(float(np.min(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistanceMetersMax": round(float(np.max(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistancePairCount": pair_road_distance_total,
        "pairwiseRoadDistanceAvailableCount": len(pair_road_distances),
        "pairwiseRoadDistanceUnavailablePairCount": pair_road_distance_total - len(pair_road_distances),
        "afterDistancesMeters": [round(v, 3) if v is not None else None for v in after],
        "baselineCoveredMask": [i in baseline_cover for i in range(n)],
        "afterCoveredMask": [i in after_cover for i in range(n)],
        "overlapMetricNote": "新旧服务重叠=选中新增候选覆盖权重中已被既有设施覆盖的权重/选中新增候选覆盖权重；候选间重叠使用需求覆盖集合 Jaccard，不使用任何固定道路距离阈值制造分散效果。",
        "perCandidate": per_candidate,
    }

def generate_walking_candidate_seeds(
    network: WalkNetwork,
    region_metric: Any,
    *,
    grid_spacing_meters: float,
    max_candidates: int,
    demand_xy: np.ndarray | list[tuple[float, float]] | None = None,
    demand_weights: np.ndarray | list[float] | None = None,
    water_metric: Any | None = None,
    existing_xy: np.ndarray | list[tuple[float, float]] | None = None,
    min_distance_to_existing_meters: float = 0.0,
    demand_influence_meters: float = 300.0,
) -> list[tuple[float, float]]:
    """沿真实步行道路边按面积/候选上限确定的间距采样潜在候选点。

    不是测量地块可建设性；仅产生 ``POTENTIAL_SPATIAL_ROAD_LOCATION``。
    """
    if not network.available or max_candidates <= 0:
        return []
    area = float(region_metric.area) if region_metric is not None and not region_metric.is_empty else 0.0
    spacing = max(20.0, min(float(grid_spacing_meters), math.sqrt(area / max(1, int(max_candidates))) * 0.95))
    demand_arr = np.asarray(demand_xy, dtype=float) if demand_xy is not None and len(demand_xy) else np.empty((0, 2), dtype=float)
    weights = np.asarray(demand_weights, dtype=float) if demand_weights is not None and len(demand_weights) else np.ones(len(demand_arr), dtype=float)
    existing = np.asarray(existing_xy, dtype=float) if existing_xy is not None and len(existing_xy) else np.empty((0, 2), dtype=float)
    raw: list[tuple[float, float]] = []
    for line in network.edge_lines:
        # 在每条边内部按 spacing 采样；边太短则用中点，保留真实道路位置。
        intervals = max(1, int(math.ceil(line.length / spacing)))
        for k in range(intervals):
            if intervals == 1:
                p = line.interpolate(0.5, normalized=True)
            else:
                p = line.interpolate((k + 0.5) / intervals, normalized=True)
            if region_metric is not None and not region_metric.is_empty and not region_metric.covers(p):
                continue
            xy = (float(p.x), float(p.y))
            raw.append(xy)
    # 确定性去重：同一米制位置只保留一次。
    dedup: dict[tuple[float, float], tuple[float, float]] = {}
    for x, y in raw:
        key = (round(x, 1), round(y, 1))
        dedup.setdefault(key, (x, y))
    seeds = list(dedup.values())
    if existing.size:
        seeds = [
            (x, y)
            for x, y in seeds
            if float(np.min(np.sqrt(np.sum((existing - np.array([x, y])) ** 2, axis=1)))) >= float(min_distance_to_existing_meters)
        ]
    if water_metric is not None and not water_metric.is_empty:
        seeds = [(x, y) for x, y in seeds if not water_metric.covers(Point(x, y))]
    if demand_arr.size and len(weights):
        # 需求权重高的道路位置优先作为候选，但所有位置仍来自同一真实道路边采样。
        scored: list[tuple[float, float, float]] = []
        for x, y in seeds:
            d = np.sqrt(np.sum((demand_arr - np.array([x, y])) ** 2, axis=1))
            influence = float(np.sum(weights * np.exp(-d / max(20.0, float(demand_influence_meters)))))
            scored.append((influence, x, y))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        ordered = [(x, y) for _, x, y in scored]
    else:
        ordered = sorted(seeds)
    # 候选采样间距来自面积/候选上限/配置（不是优化器里的任意固定分散阈值）；
    # 避免把所有短 OSM 边的中点当作密集候选。
    selected: list[tuple[float, float]] = []
    min_separation = max(20.0, spacing * 0.75)
    for x, y in ordered:
        if all(math.hypot(x - sx, y - sy) >= min_separation for sx, sy in selected):
            selected.append((x, y))
            if len(selected) >= int(max_candidates):
                break
    return selected
