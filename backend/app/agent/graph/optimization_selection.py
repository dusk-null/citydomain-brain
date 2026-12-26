"""Apply a solver solution to candidate flags and walking evidence."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from app.spatial.accessibility.walking import evaluate_walking_selection
from app.spatial.optimization.p_median_p_center import (
    P_CENTER_ALGORITHM_NAME,
    P_MEDIAN_ALGORITHM_NAME,
    solve_p_center,
    solve_p_median,
)

logger = logging.getLogger(__name__)

EUCLIDEAN_SELECTION_METHOD = "MCLP_CP_SAT"
NO_UNMET_DEMAND_SELECTION_METHOD = "NONE_NO_UNMET_DEMAND"
NO_CANDIDATES_SELECTION_METHOD = "NONE_NO_CANDIDATES"
UNOPTIMIZED_SELECTION_METHOD = "SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED"


def run_standalone_walking_solvers(
    matrix: dict[str, Any],
    k: int,
    time_limit_seconds: float,
    eligible_candidates: Sequence[bool] | None = None,
) -> dict[str, Any]:
    """Independent p-Median / p-Center disclosures on the same road distance matrix."""
    weights = [float(v) for v in (matrix.get("weights") or [])]
    baseline = matrix.get("baselineDistancesMeters") or []
    candidate_distances = matrix.get("candidateDistancesMeters") or []
    candidate_count = max((len(row) for row in candidate_distances), default=0)
    if eligible_candidates is not None:
        if len(eligible_candidates) != candidate_count:
            raise ValueError("eligible_candidates length does not match road distance matrix")
        active = [idx for idx, allowed in enumerate(eligible_candidates) if allowed]
        if len(active) != candidate_count:
            candidate_distances = [
                [(row[idx] if idx < len(row) else None) for idx in active] for row in candidate_distances
            ]
    else:
        active = list(range(candidate_count))
    section: dict[str, Any] = {
        "note": "同一路网阻抗距离矩阵上的独立标准模型（p-Median 最小化加权出行距离；p-Center 最小化最差最近设施距离），"
        "均以既有设施为固定基线，与主模型的字典序多目标解并列披露，不替代主推荐。",
        "timeLimitSeconds": float(time_limit_seconds),
        "pMedian": None,
        "pCenter": None,
    }
    for key, solver, algorithm in (
        ("pMedian", solve_p_median, P_MEDIAN_ALGORITHM_NAME),
        ("pCenter", solve_p_center, P_CENTER_ALGORITHM_NAME),
    ):
        try:
            solution = solver(
                demand_weights=weights,
                candidate_distances=candidate_distances,
                baseline_distances=baseline,
                k=int(k),
                time_limit_seconds=float(time_limit_seconds),
            )
            summary = solution.summary()
            if len(active) != candidate_count:
                original_indices = list(summary.get("selectedIndices") or [])
                summary["selectedIndices"] = [
                    active[idx] for idx in original_indices if isinstance(idx, int) and 0 <= idx < len(active)
                ]
                summary["selectedCount"] = len(summary["selectedIndices"])
                summary["candidateCount"] = candidate_count
                summary["eligibleCandidateCount"] = len(active)
            summary["algorithmName"] = algorithm
            section[key] = summary
        except Exception as exc:  # noqa: BLE001 - 对照模型失败不阻断主流程，显式披露
            logger.warning("独立 %s 求解失败：%s: %s", algorithm, type(exc).__name__, exc)
            section[key] = {"status": "ERROR", "algorithmName": algorithm, "message": f"{type(exc).__name__}: {exc}"}
    return section


def apply_primary_selection(
    *,
    candidates: Sequence[Any],
    candidates_by_index: dict[int, Any],
    solution: Any,
    walking_primary: bool,
    road_model_name: str,
) -> tuple[list[str], str]:
    for cand in candidates:
        cand.selectedByOptimization = False
        cand.optimizationGroupRank = None
    selected_ids: list[str] = []
    if solution.has_solution:
        for rank, idx in enumerate(solution.selected_indices, start=1):
            candidate = candidates_by_index.get(idx)
            if candidate is not None:
                candidate.selectedByOptimization = True
                candidate.optimizationGroupRank = rank
                selected_ids.append(candidate.candidateId)
        return selected_ids, road_model_name if walking_primary else EUCLIDEAN_SELECTION_METHOD
    if solution.status == "NO_UNMET_DEMAND":
        return selected_ids, NO_UNMET_DEMAND_SELECTION_METHOD
    if not candidates:
        return selected_ids, NO_CANDIDATES_SELECTION_METHOD
    return selected_ids, UNOPTIMIZED_SELECTION_METHOD


def attach_walking_selection(
    *,
    walking_access: dict[str, Any],
    walking_matrix: dict[str, Any] | None,
    solution: Any,
    candidates_by_index: Sequence[Any],
    selected_ids: Sequence[str],
    k: int,
    auto_full_coverage_suppress: bool,
    suppressed_basis: str,
    standalone_time_limit: float,
) -> None:
    if walking_matrix is None:
        return
    walking_access["selectedEvaluation"] = evaluate_walking_selection(
        walking_matrix,
        [int(i) for i in solution.selected_indices] if solution.has_solution else [],
    )
    walking_access["selectedCandidateIds"] = list(selected_ids)
    by_index = {candidate.index: candidate for candidate in candidates_by_index}
    for entry in walking_access["selectedEvaluation"].get("perCandidate", []) or []:
        idx = int(entry.get("candidateIndex", -1))
        if idx in by_index:
            entry["candidateId"] = by_index[idx].candidateId
    if auto_full_coverage_suppress:
        walking_access["standaloneSolvers"] = {"suppressedBy": suppressed_basis}
        return
    standalone = run_standalone_walking_solvers(
        walking_matrix,
        k,
        standalone_time_limit,
        eligible_candidates=walking_matrix.get("eligibleCandidates"),
    )
    primary_selection = sorted(int(i) for i in solution.selected_indices) if solution.has_solution else []
    for key in ("pMedian", "pCenter"):
        item = standalone.get(key)
        if not isinstance(item, dict) or not isinstance(item.get("selectedIndices"), list):
            continue
        indices = [int(j) for j in item["selectedIndices"] if isinstance(j, (int, float))]
        item["selectedCandidateIds"] = [candidates_by_index[j].candidateId for j in indices if 0 <= j < len(candidates_by_index)]
        item["sameAsPrimarySelection"] = sorted(indices) == primary_selection
    walking_access["standaloneSolvers"] = standalone


__all__ = [
    "EUCLIDEAN_SELECTION_METHOD",
    "NO_CANDIDATES_SELECTION_METHOD",
    "NO_UNMET_DEMAND_SELECTION_METHOD",
    "UNOPTIMIZED_SELECTION_METHOD",
    "apply_primary_selection",
    "attach_walking_selection",
    "run_standalone_walking_solvers",
]
