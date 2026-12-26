"""Business recommendation output for a completed optimization run.

Keeps suggested-facility-count rules independent from the graph node, solver output
objects, and presentation payload assembly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.facility_count import (
    SUPPRESSED_FULL_COVERAGE_BASIS,
    full_coverage_walking_rationale,
    reconcile_suggested_facility_count,
)

WALKING_MARGINAL_BENEFIT_BASIS = "WALKING_NETWORK_MARGINAL_BENEFIT"
WALKING_NO_BENEFIT_BASIS = "AUTO_ESTIMATED_SUPPRESSED_NO_WALKING_BENEFIT"
RECONCILED_NO_SELECTED_BASIS = "RECONCILED_NO_SELECTED_FACILITY"
MIN_COVERAGE_BENEFIT = 1e-9
MIN_TRAVEL_BENEFIT_METERS = 0.01
FINAL_NO_SOLUTION_STATUSES = ("NO_UNMET_DEMAND", "NO_COVERAGE_GAIN", "NO_CANDIDATES")


@dataclass(frozen=True)
class RecommendationDecision:
    suggested_count: int
    basis: str
    rationale: str


def _metric(evaluation: dict[str, Any], key: str) -> float:
    return float(evaluation.get(key) or 0.0)


def reconcile_optimization_recommendation(
    *,
    requested_count: int,
    count_source: str,
    area_coverage_ratio: float | None,
    demand_coverage_ratio: float | None,
    walking_primary: bool,
    suggested_eval: dict[str, Any] | None,
    has_solution: bool,
    selected_ids: Sequence[str],
    solution_status: str,
    auto_full_coverage_suppress: bool,
) -> RecommendationDecision:
    """Resolve the suggested count after the primary optimization outcome is known."""
    if auto_full_coverage_suppress:
        return RecommendationDecision(0, SUPPRESSED_FULL_COVERAGE_BASIS, full_coverage_walking_rationale())

    if count_source == "AUTO_ESTIMATED" and walking_primary and suggested_eval is not None:
        mean_improvement = _metric(suggested_eval, "meanTravelImprovementMeters")
        worst_improvement = _metric(suggested_eval, "worstTravelImprovementMeters")
        coverage_improvement = _metric(suggested_eval, "coverageImprovement")
        has_marginal_benefit = bool(
            has_solution
            and selected_ids
            and (
                coverage_improvement > MIN_COVERAGE_BENEFIT
                or mean_improvement > MIN_TRAVEL_BENEFIT_METERS
                or worst_improvement > MIN_TRAVEL_BENEFIT_METERS
            )
        )
        if has_marginal_benefit:
            count = len(selected_ids)
            rationale = (
                "按真实步行路网与多目标结果校正：现状路网覆盖率 "
                f"{suggested_eval.get('baselineCoverageRatio', 0.0):.4f} → {suggested_eval.get('afterCoverageRatio', 0.0):.4f}，"
                f"加权平均出行距离改善 {mean_improvement:.1f} m，最差出行距离改善 {worst_improvement:.1f} m；"
                f"模型实际选出 {count} 个互不冗余（分层目标下）的推荐点，因此业务建议为 {count} 家。"
                "该建议不来自面积配额，而是路网优化结果；若请求预算大于实际选出数，目标函数认为额外设施不增加覆盖或出行收益。"
            )
            return RecommendationDecision(count, WALKING_MARGINAL_BENEFIT_BASIS, rationale)
        rationale = (
            "按真实步行路网与多目标结果校正：现状路网覆盖率 "
            f"{suggested_eval.get('baselineCoverageRatio', 0.0):.4f}，平均/最差出行距离未显示可改善的候选收益或没有可行解；"
            "当前没有足够的新增需求，暂不建议新增；没有伪造候选点或推荐坐标。"
        )
        return RecommendationDecision(0, WALKING_NO_BENEFIT_BASIS, rationale)

    count, basis, rationale = reconcile_suggested_facility_count(
        requested_count=requested_count,
        count_source=count_source,
        area_coverage_ratio=float(area_coverage_ratio or 0.0),
        demand_coverage_ratio=float(demand_coverage_ratio or 0.0),
    )
    if (
        not has_solution
        and not selected_ids
        and solution_status in FINAL_NO_SOLUTION_STATUSES
        and basis != SUPPRESSED_FULL_COVERAGE_BASIS
    ):
        rationale = (
            f"请求新增预算为 {requested_count} 家；MCLP/组合优化状态 {solution_status}，"
            "候选池中实际选中 0 个（selectionShortfall="
            f"{max(0, requested_count - len(selected_ids))}）。业务建议新增数量校正为 0 家；"
            "请求预算仅保留为分析预算，不代表已验证的新增需求或推荐点。"
        )
        return RecommendationDecision(0, RECONCILED_NO_SELECTED_BASIS, rationale)
    return RecommendationDecision(count, basis, rationale)


__all__ = [
    "FINAL_NO_SOLUTION_STATUSES",
    "MIN_COVERAGE_BENEFIT",
    "MIN_TRAVEL_BENEFIT_METERS",
    "RECONCILED_NO_SELECTED_BASIS",
    "RecommendationDecision",
    "WALKING_MARGINAL_BENEFIT_BASIS",
    "WALKING_NO_BENEFIT_BASIS",
    "reconcile_optimization_recommendation",
]
