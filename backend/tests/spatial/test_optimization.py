"""MCLP 优化与单点评分区分测试。"""

from __future__ import annotations

import itertools
import math
import random

import pytest

from app.spatial.optimization.mclp import solve_mclp


def _brute_force_opt(weights, covering, k, n):
    best = 0.0
    for size in range(0, min(k, n) + 1):
        for chosen in itertools.combinations(range(n), size):
            covered = sum(w for w, cs in zip(weights, covering, strict=True) if any(c in chosen for c in cs))
            best = max(best, covered)
    return best


def test_known_case_mclp_beats_single_point_top_k():
    weights = [10.0, 10.0, 10.0, 1.0]
    # 候选 0 覆盖需求 0,1,2（单点评分最高 30）；候选 1 覆盖 0,1（20）；候选 2 覆盖 2,3（11）
    covering = [[0, 1], [0, 1], [0, 2], [2]]
    k = 2
    top_k_single_point = {0, 1}
    result = solve_mclp(weights, covering, k, time_limit_seconds=2.0, candidate_count=3)
    assert result.status == "OPTIMAL"
    chosen = set(result.selected_indices)
    assert chosen != top_k_single_point
    assert result.objective_weight == pytest.approx(31.0)
    # 约束：选择数不超过 k
    assert len(result.selected_indices) <= k
    # 结果必须同时覆盖需求 3（只有候选 2 能覆盖）
    assert 2 in chosen


def test_mclp_matches_brute_force_random_instances():
    rng = random.Random(20261217)
    for _ in range(12):
        n_candidates = rng.randint(2, 7)
        n_demand = rng.randint(2, 9)
        weights = [float(rng.randint(1, 20)) for _ in range(n_demand)]
        covering = []
        for _ in range(n_demand):
            cs = [j for j in range(n_candidates) if rng.random() < 0.45]
            covering.append(cs)
        k = rng.randint(1, n_candidates)
        expected = _brute_force_opt(weights, covering, k, n_candidates)
        result = solve_mclp(weights, covering, k, time_limit_seconds=3.0, candidate_count=n_candidates)
        assert result.status == "OPTIMAL"
        assert result.objective_weight == pytest.approx(expected, abs=1e-5)
        assert len(result.selected_indices) <= k


def test_facility_count_constraint_at_most_k():
    weights = [5.0] * 6
    covering = [[0], [1], [2], [3], [4], [5]]
    result = solve_mclp(weights, covering, 3, time_limit_seconds=1.0, candidate_count=6)
    assert result.status == "OPTIMAL"
    assert len(result.selected_indices) == 3
    assert result.objective_weight == pytest.approx(15.0)


def test_zero_weight_or_no_candidates_statuses():
    no_candidates = solve_mclp([1.0, 2.0], [[], []], 2, candidate_count=0)
    assert no_candidates.status == "NO_CANDIDATES"
    assert not no_candidates.has_solution
    no_demand = solve_mclp([0.0, 0.0], [[0], [0]], 1, time_limit_seconds=1.0, candidate_count=1)
    assert no_demand.status == "NO_UNMET_DEMAND"
    assert no_demand.selected_indices == []
    invalid_k = solve_mclp([1.0], [[0]], 0, candidate_count=1)
    assert invalid_k.status == "INVALID_INPUT"
    # Coverage already fully satisfied: even with no candidates, the reason is no unmet demand.
    fully_covered = solve_mclp([0.0, 0.0], [[], []], 2, candidate_count=0)
    assert fully_covered.status == "NO_UNMET_DEMAND"
    assert not fully_covered.has_solution
    # Candidates exist and demand is positive, but the coverage matrix links no candidate.
    no_link = solve_mclp([1.0, 2.0], [[], []], 2, candidate_count=1)
    assert no_link.status == "NO_COVERAGE_GAIN"
    assert no_link.selected_indices == [] and not no_link.has_solution


def test_unsolvable_demand_points_are_excluded_not_infeasible():
    # 第一个需求点没有任何候选覆盖，不能计入目标；第二个需求可被候选 0 覆盖
    result = solve_mclp([10.0, 3.0], [[], [0]], 1, time_limit_seconds=1.0, candidate_count=1)
    assert result.status == "OPTIMAL"
    assert result.selected_indices == [0]
    assert result.objective_weight == pytest.approx(3.0)


def test_summary_records_algorithm_constraints_and_gap_field():
    result = solve_mclp([1.0], [[0]], 1, time_limit_seconds=1.0, candidate_count=1)
    summary = result.summary()
    assert summary["algorithmName"] == "MCLP_CP_SAT"
    assert summary["algorithmVersion"]
    assert summary["solver"].startswith("Google OR-Tools")
    assert summary["status"] == "OPTIMAL"
    assert "gap" in summary
    assert summary["constraints"]["facilityBudget"]["k"] == 1
    assert summary["solveTimeMs"] >= 0
    assert math.isfinite(summary["objectiveValue"])
