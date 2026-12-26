"""Unit tests for the extracted optimization recommendation domain policy."""

from __future__ import annotations

from app.domain.facility_count import SUPPRESSED_FULL_COVERAGE_BASIS
from app.domain.optimization_recommendation import (
    RECONCILED_NO_SELECTED_BASIS,
    WALKING_MARGINAL_BENEFIT_BASIS,
    reconcile_optimization_recommendation,
)


def _decision(**overrides):
    params = {
        "requested_count": 2,
        "count_source": "AUTO_ESTIMATED",
        "area_coverage_ratio": 0.5,
        "demand_coverage_ratio": 0.5,
        "walking_primary": False,
        "suggested_eval": None,
        "has_solution": True,
        "selected_ids": [],
        "solution_status": "OPTIMAL",
        "auto_full_coverage_suppress": False,
    }
    params.update(overrides)
    return reconcile_optimization_recommendation(**params)


def test_full_coverage_suppression_uses_domain_basis_and_rationale():
    decision = _decision(
        area_coverage_ratio=1.0,
        demand_coverage_ratio=1.0,
        auto_full_coverage_suppress=True,
    )
    assert decision.suggested_count == 0
    assert decision.basis == SUPPRESSED_FULL_COVERAGE_BASIS
    assert "出行距离" in decision.rationale


def test_walking_marginal_benefit_uses_selected_non_redundant_count():
    decision = _decision(
        walking_primary=True,
        selected_ids=["cand_a", "cand_b"],
        suggested_eval={
            "baselineCoverageRatio": 0.8,
            "afterCoverageRatio": 1.0,
            "coverageImprovement": 0.2,
            "meanTravelImprovementMeters": 42.0,
            "worstTravelImprovementMeters": 20.0,
        },
    )
    assert decision.suggested_count == 2
    assert decision.basis == WALKING_MARGINAL_BENEFIT_BASIS
    assert "cand_a" not in decision.rationale and "业务建议为 2 家" in decision.rationale


def test_no_selected_facility_reconciles_requested_budget_to_zero():
    decision = _decision(
        requested_count=3,
        count_source="USER_EXPLICIT",
        walking_primary=False,
        has_solution=False,
        selected_ids=[],
        solution_status="NO_UNMET_DEMAND",
    )
    assert decision.suggested_count == 0
    assert decision.basis == RECONCILED_NO_SELECTED_BASIS
    assert "selectionShortfall=3" in decision.rationale
