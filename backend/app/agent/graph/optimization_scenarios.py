"""Pure What-if scenario projection for optimization results."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from app.spatial.accessibility.walking import evaluate_walking_selection
from app.spatial.optimization.mclp import McplpSolution


def build_optimization_scenarios(
    *,
    requested_counts: Iterable[int],
    primary_count: int,
    primary_solution: McplpSolution,
    solve_primary: Callable[[int], McplpSolution],
    candidates_by_index: dict[int, Any],
    walking_primary: bool,
    walking_matrix: dict[str, Any] | None,
    walking_access: dict[str, Any],
    candidate_result: Any,
    on_solution: Callable[[McplpSolution], None] | None = None,
) -> list[dict[str, Any]]:
    scenarios: list[dict[str, Any]] = []
    counts = {int(c) for c in requested_counts if int(c) > 0}
    counts.add(primary_count)
    for count in sorted(counts):
        solution = primary_solution if count == primary_count else solve_primary(count)
        if on_solution is not None:
            on_solution(solution)
        scenario_ids = [candidates_by_index[j].candidateId for j in solution.selected_indices if j in candidates_by_index]
        if solution.has_solution:
            if walking_primary and walking_matrix is not None:
                evaluation = evaluate_walking_selection(walking_matrix, [int(i) for i in solution.selected_indices])
                scenarios.append(
                    {
                        "facilityCount": count,
                        "selectedCount": len(scenario_ids),
                        "selectedCandidateIds": scenario_ids,
                        "status": solution.status,
                        "hasSolution": True,
                        "analysisMode": "WALKING_NETWORK",
                        "objectiveValue": round(float(solution.objective_weight), 6),
                        "newlyCoveredWeight": round(float(evaluation["addedCoveredWeight"]), 6),
                        "baselineCoveredWeight": evaluation["baselineCoveredWeight"],
                        "totalDemandWeight": round(float(sum(walking_matrix["weights"])), 6),
                        "coverageRatioBefore": evaluation["baselineCoverageRatio"],
                        "coverageRatioAfter": evaluation["afterCoverageRatio"],
                        "improvement": evaluation["coverageImprovement"],
                        "meanTravelBeforeMeters": evaluation["baselineMeanTravelMeters"],
                        "meanTravelAfterMeters": evaluation["afterMeanTravelMeters"],
                        "meanTravelImprovementMeters": evaluation["meanTravelImprovementMeters"],
                        "worstTravelBeforeMeters": evaluation["baselineWorstTravelMeters"],
                        "worstTravelAfterMeters": evaluation["afterWorstTravelMeters"],
                        "worstTravelImprovementMeters": evaluation["worstTravelImprovementMeters"],
                        "overlapWithExistingRatio": evaluation["overlapWithExistingRatio"],
                        "solveTimeMs": round(solution.solve_time_ms, 3),
                        "gap": round(solution.gap, 6) if solution.gap is not None else None,
                        "solver": "OR-Tools CP-SAT",
                        "assumption": "同一真实步行路网快照、需求代理权重、候选集、服务半径与既有覆盖基线；覆盖为路网最短路口径，不是真实人口或未来收益",
                    }
                )
            else:
                new_weight = float(solution.objective_weight)
                after_ratio = (
                    (candidate_result.baselineCoveredWeight + new_weight) / candidate_result.totalDemandWeight
                    if candidate_result.totalDemandWeight > 0
                    else 0.0
                )
                scenarios.append(
                    {
                        "facilityCount": count,
                        "selectedCount": len(scenario_ids),
                        "selectedCandidateIds": scenario_ids,
                        "status": solution.status,
                        "hasSolution": True,
                        "analysisMode": "EUCLIDEAN_FALLBACK",
                        "objectiveValue": round(new_weight, 6),
                        "newlyCoveredWeight": round(new_weight, 6),
                        "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
                        "totalDemandWeight": candidate_result.totalDemandWeight,
                        "coverageRatioBefore": round(candidate_result.baselineCoverageRatio, 6),
                        "coverageRatioAfter": round(min(1.0, after_ratio), 6),
                        "improvement": round(after_ratio - candidate_result.baselineCoverageRatio, 6),
                        "solveTimeMs": round(solution.solve_time_ms, 3),
                        "gap": round(solution.gap, 6) if solution.gap is not None else None,
                        "solver": "OR-Tools CP-SAT",
                        "assumption": "欧氏距离降级模式：同一数据快照、需求代理网格、候选集、服务半径与既有覆盖基线；仅比较新增代理需求覆盖权重变化，不代表真实人口、步行可达性或未来收益",
                    }
                )
        else:
            baseline_ratio = (
                float(walking_access.get("baselineNetworkCoverageRatio", 0.0))
                if walking_primary
                else round(candidate_result.baselineCoverageRatio, 6)
            )
            scenarios.append(
                {
                    "facilityCount": count,
                    "selectedCount": 0,
                    "selectedCandidateIds": [],
                    "status": solution.status,
                    "hasSolution": False,
                    "analysisMode": "WALKING_NETWORK" if walking_primary else "EUCLIDEAN_FALLBACK",
                    "objectiveValue": 0.0,
                    "newlyCoveredWeight": 0.0,
                    "baselineCoveredWeight": walking_access.get("baselineCoveredWeight", 0.0)
                    if walking_primary
                    else candidate_result.baselineCoveredWeight,
                    "totalDemandWeight": walking_access.get("totalDemandWeight", 0.0)
                    if walking_primary
                    else candidate_result.totalDemandWeight,
                    "coverageRatioBefore": baseline_ratio,
                    "coverageRatioAfter": None,
                    "improvement": None,
                    "solveTimeMs": round(solution.solve_time_ms, 3),
                    "gap": round(solution.gap, 6) if solution.gap is not None else None,
                    "solver": "OR-Tools CP-SAT",
                    "assumption": "同一数据快照、需求代理/路网口径、候选集、服务半径与既有覆盖基线；未获得可行解，不能给出覆盖变化结论",
                }
            )
    return scenarios


__all__ = ["build_optimization_scenarios"]
