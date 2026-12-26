"""Pure result/DTO assembly for the optimization node.

Keeps response-shape construction out of the optimization orchestration method while
leaving solver and business-rule decisions in their owning modules.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def build_demand_payload(demand_grid: Any, candidate_result: Any) -> dict[str, Any]:
    return {
        "basis": demand_grid.basis,
        "basisLabel": demand_grid.basis_label,
        "isProxy": True,
        "notPopulation": True,
        "demandPointCount": len(demand_grid.points),
        "spacingMeters": round(demand_grid.spacing_meters, 2),
        "anchorCount": demand_grid.anchor_count,
        "totalDemandWeight": candidate_result.totalDemandWeight,
        "totalUncoveredWeight": candidate_result.totalUncoveredWeight,
        "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
        "baselineCoveredPoints": candidate_result.baselineCoveredPoints,
        "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
        "warnings": list(demand_grid.warnings),
    }


def build_scoring_payload(candidate_result: Any) -> dict[str, Any]:
    return {
        "version": candidate_result.scoringVersion,
        "weightsOriginal": candidate_result.weights_original,
        "weightsApplied": candidate_result.weights_applied,
        "unavailableDimensions": candidate_result.unavailable_dimensions,
        "note": "单点评分：加权和仅评价候选点自身；某维度数据缺失时标记不可用并仅对有效维度重新归一化",
    }


def build_candidate_audit(
    candidate_result: Any,
    *,
    input_candidate_count: int,
    selected_ids: Sequence[str],
    solution_status: str,
) -> dict[str, Any]:
    candidate_audit = dict(candidate_result.audit or {})
    audit_counts = dict(candidate_audit.get("counts") or {})
    audit_counts["mclpInputCandidateCount"] = input_candidate_count
    audit_counts["mclpSelectedCount"] = len(selected_ids)
    candidate_audit.update(audit_counts)
    candidate_audit["counts"] = audit_counts
    audit_stages = [
        stage
        for stage in (candidate_audit.get("stages") or [])
        if stage.get("stage") not in ("MCLP_INPUT", "MCLP_SELECTION")
    ]
    audit_stages.extend(
        [
            {"stage": "MCLP_INPUT", "executed": True, "count": input_candidate_count, "reason": None},
            {"stage": "MCLP_SELECTION", "executed": True, "count": len(selected_ids), "reason": solution_status},
        ]
    )
    candidate_audit["stages"] = audit_stages
    return candidate_audit


def build_candidate_items(cands: Sequence[Any], walking_access: dict[str, Any]) -> list[dict[str, Any]]:
    walking_candidate_by_index = {
        int(item.get("candidateIndex", -1)): item
        for item in (walking_access.get("candidateSummaries") or [])
        if item.get("candidateIndex") is not None
    }
    selected_by_index = {
        int(item.get("candidateIndex", -1)): item
        for item in ((walking_access.get("selectedEvaluation") or {}).get("perCandidate") or [])
        if item.get("candidateIndex") is not None
    }
    candidate_items: list[dict[str, Any]] = []
    for cand in cands:
        item = cand.api_item()
        walking_item = walking_candidate_by_index.get(cand.index)
        if walking_item:
            item["walkingSnapped"] = walking_item.get("snapped")
            item["walkingSnapDistanceMeters"] = walking_item.get("snapDistanceMeters")
            item["walkingSnapReason"] = walking_item.get("snapReason")
            item["roadNetworkGainWeightStandalone"] = walking_item.get("coverageGainWeight")
            item["roadNetworkOverlapWithExistingWeight"] = walking_item.get("overlapWithBaselineWeight")
            item["nearestExistingRoadNetworkDistanceMeters"] = walking_item.get("nearestExistingRoadDistanceMeters")
        selected_item = selected_by_index.get(cand.index)
        if selected_item:
            item["recommendationMetrics"] = selected_item
        candidate_items.append(item)
    return candidate_items


def build_candidate_payload(
    *,
    task_id: str,
    cands: Sequence[Any],
    selected_ids: Sequence[str],
    candidate_count: int,
    input_candidate_count: int,
    selected_facility_count: int,
    suggested_count: int,
    suggested_basis: str,
    suggested_rationale: str,
    walking_primary: bool,
    walking_access: dict[str, Any],
    selection_method: str,
    candidate_audit: dict[str, Any],
    scenarios: list[dict[str, Any]],
    scoring_payload: dict[str, Any],
    demand_payload: dict[str, Any],
    candidate_result: Any,
    coverage: Any,
    strategy: Any,
    solution: Any,
    k: int,
    road_model_name: str,
    road_model_version: str,
    euclidean_name: str,
    euclidean_version: str,
    generated_at: str,
) -> dict[str, Any]:
    return {
        "taskId": task_id,
        "coordinateSystem": "WGS84",
        "coordinateSemantic": "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）",
        "items": build_candidate_items(cands, walking_access),
        "candidateCount": candidate_count,
        "suggestedFacilityCount": suggested_count,
        "suggestedFacilityCountSource": suggested_basis,
        "suggestedFacilityCountRationale": suggested_rationale,
        "selectedFacilityCount": selected_facility_count,
        "candidateAudit": candidate_audit,
        "selectionMethod": selection_method,
        "analysisMode": "WALKING_NETWORK" if walking_primary else "EUCLIDEAN_FALLBACK",
        "optimizationModel": road_model_name if walking_primary else "MCLP_CP_SAT",
        "walkingAccessibility": walking_access,
        "candidateShortfall": max(0, k - input_candidate_count),
        "selectionShortfall": max(0, k - selected_facility_count),
        "algorithmName": road_model_name if walking_primary else euclidean_name,
        "algorithmVersion": road_model_version if walking_primary else euclidean_version,
        "optimizationStatus": solution.status,
        "optimizationSummary": solution.summary(),
        "optimizationMessage": solution.message,
        "selectedCandidateIds": list(selected_ids),
        "selectedCount": selected_facility_count,
        "requestedFacilityCount": k,
        "whatIf": scenarios,
        "scoring": scoring_payload,
        "demandGrid": demand_payload,
        "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
        "coverageAreaCoverageRatio": float(coverage.area_coverage_ratio or 0.0),
        "demandBaselineCoverageRatio": float(candidate_result.baselineCoverageRatio or 0.0),
        "limitations": list(strategy.disclaimers),
        "generatedAt": generated_at,
    }


def build_optimization_summary(
    *,
    solution: Any,
    selection_method: str,
    selected_ids: Sequence[str],
    scenarios: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "status": solution.status,
        "hasSolution": solution.has_solution,
        "selectionMethod": selection_method,
        "selectedCandidateIds": list(selected_ids),
        "selectedCount": len(selected_ids),
        "objectiveValue": round(solution.objective_weight, 6),
        "gap": round(solution.gap, 6) if solution.gap is not None else None,
        "solveTimeMs": round(solution.solve_time_ms, 3),
        "whatIfCount": len(scenarios),
    }


def build_optimization_warnings(
    *,
    base_warnings: Sequence[str],
    solution: Any,
    walking_primary: bool,
    facility_label: str,
    count_source: str,
    suggested_count: int,
    suggested_rationale: str,
    k: int,
    time_limit: float,
    input_candidate_count: int,
    selected_count: int,
) -> list[str]:
    warnings = list(base_warnings)
    model_label = "路网多目标模型" if walking_primary else "MCLP"
    if solution.status == "FEASIBLE":
        warnings.append(f"{model_label}在 {time_limit:g} 秒时间限制内仅找到可行解，未证明最优")
    elif solution.status == "NO_UNMET_DEMAND":
        if walking_primary:
            warnings.append(
                "路网多目标状态 NO_UNMET_DEMAND：现状需求点的路网覆盖已达到服务阈值，且候选点不能改善其出行距离；没有新增需求，未产生推荐点。"
            )
        else:
            warnings.append(
                f"MCLP 状态 NO_UNMET_DEMAND：现状面积与需求代理覆盖已充分，没有尚未被既有{facility_label}覆盖的正权重需求，"
                "新增覆盖增益为0（欧氏降级模式）；未产生推荐候选点。"
            )
        if suggested_count == 0 and count_source == "AUTO_ESTIMATED":
            warnings.append(f"自动建议新增数量已按实际覆盖结果调整为0：{suggested_rationale}")
    elif not solution.has_solution:
        warnings.append(
            f"{model_label}未获得可行解（状态 {solution.status}）：候选点列表仅代表单点评分排序，不代表组合最优，不可直接作为推荐方案"
        )
    if input_candidate_count < k and input_candidate_count:
        warnings.append(f"满足硬约束的候选点仅 {input_candidate_count} 个，少于请求新增设施数量 {k}")
    if solution.has_solution and selected_count < k:
        warnings.append(
            f"{model_label}实际只选择 {selected_count} 个候选点，少于请求预算 {k}：没有伪造额外推荐坐标；"
            "可能原因是可用候选不足，或分层目标下额外候选不增加覆盖/出行收益。"
        )
    return warnings


__all__ = [
    "build_candidate_audit",
    "build_candidate_items",
    "build_candidate_payload",
    "build_demand_payload",
    "build_optimization_summary",
    "build_optimization_warnings",
    "build_scoring_payload",
]
