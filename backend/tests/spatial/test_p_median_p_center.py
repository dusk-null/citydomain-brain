"""独立 p-Median / p-Center 求解器的确定性单元测试（合成距离矩阵，不依赖路网构建）。"""

from __future__ import annotations

import pytest

from app.spatial.optimization.p_median_p_center import (
    P_CENTER_ALGORITHM_NAME,
    P_MEDIAN_ALGORITHM_NAME,
    solve_p_center,
    solve_p_median,
)

# 需求权重 [10, 1, 1]；候选对各需求的距离（米）；基线 = 500 米（现状较远，可改善）
_CANDIDATE_DISTANCES = [
    [10.0, 40.0, 200.0],
    [40.0, 20.0, 30.0],
    [200.0, 30.0, 25.0],
]
_BASELINE = [500.0, 500.0, 500.0]
_WEIGHTS = [10.0, 1.0, 1.0]


def test_p_median_minimizes_weighted_travel_distance_and_p_center_minimizes_worst():
    median = solve_p_median(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=_BASELINE,
        k=1,
        time_limit_seconds=3.0,
    )
    assert median.status == "OPTIMAL" and median.selected_indices == [0]
    # 候选0: 10*10 + 1*40 + 1*200 = 340；候选1: 450；候选2: 2055
    assert median.objective_weight == pytest.approx(340.0, abs=0.01)
    assert median.extra["meanTravelMeters"] == pytest.approx(340.0 / 12.0, abs=0.01)
    assert median.algorithm_name == P_MEDIAN_ALGORITHM_NAME

    center = solve_p_center(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=_BASELINE,
        k=1,
        time_limit_seconds=3.0,
    )
    # p-Center 只关心最差距离：候选1 最差 40，优于候选0/2 的 200 → 选中候选1，与 p-Median 不同
    assert center.status == "OPTIMAL" and center.selected_indices == [1]
    assert center.objective_weight == pytest.approx(40.0, abs=0.01)
    assert center.extra["worstTravelMeters"] == pytest.approx(40.0, abs=0.01)
    assert center.algorithm_name == P_CENTER_ALGORITHM_NAME


def test_existing_facilities_are_fixed_open_and_only_improvements_count():
    baseline = [15.0, 100.0, 100.0]
    median = solve_p_median(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=baseline,
        k=1,
        time_limit_seconds=3.0,
    )
    # 候选0: 10*10 + 1*40 + 1*100 = 240；候选1: 10*15 + 1*20 + 1*30 = 200
    assert median.selected_indices == [1]
    assert median.objective_weight == pytest.approx(200.0, abs=0.01)
    assert median.extra["baselineWeightedTravelMeters"] == pytest.approx(10 * 15 + 100 + 100, abs=0.01)

    # 候选即便存在，若不能改善任何需求（全部 ≥ 基线），不选择任何设施
    no_gain = solve_p_median(
        demand_weights=[1.0, 1.0, 1.0],
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=[5.0, 5.0, 5.0],
        k=2,
        time_limit_seconds=3.0,
    )
    assert no_gain.status == "NO_IMPROVEMENT" and no_gain.selected_indices == []


def test_unreachable_demand_is_not_treated_as_zero_and_reach_weight_is_lexicographic():
    weights = [1.0, 3.0]
    baseline = [None, None]
    distances = [
        [10.0, None, None],
        [None, None, 20.0],
    ]
    median = solve_p_median(
        demand_weights=weights,
        candidate_distances=distances,
        baseline_distances=baseline,
        k=1,
        time_limit_seconds=3.0,
    )
    # 只能服务一个需求时优先可达权重最大（3 > 1），选候选2
    assert median.selected_indices == [2]
    assert median.extra["servedDemandWeight"] == pytest.approx(3.0, abs=1e-6)
    assert median.extra["unservedDemandWeight"] == pytest.approx(1.0, abs=1e-6)
    assert median.objective_weight == pytest.approx(3.0 * 20.0, abs=0.01)

    center = solve_p_center(
        demand_weights=weights,
        candidate_distances=distances,
        baseline_distances=baseline,
        k=1,
        time_limit_seconds=3.0,
    )
    assert center.selected_indices == [2]
    assert center.extra["unservedDemandWeight"] == pytest.approx(1.0, abs=1e-6)
    assert center.objective_weight == pytest.approx(20.0, abs=0.01)

    # 所有候选与正权重需求都不可达（None）：明确拒绝，不把 None 当 0 距离
    all_none = solve_p_median(
        demand_weights=[1.0, 1.0],
        candidate_distances=[[None, None], [None, None]],
        baseline_distances=[10.0, 10.0],
        k=1,
        time_limit_seconds=3.0,
    )
    assert all_none.status == "NO_IMPROVEMENT" and all_none.objective_weight == 0.0
    never_reachable = solve_p_median(
        demand_weights=[1.0],
        candidate_distances=[[None, None]],
        baseline_distances=[None],
        k=1,
        time_limit_seconds=3.0,
    )
    assert never_reachable.status == "NO_REACHABLE_CANDIDATE"


def test_facility_budget_fills_up_to_k_without_worsening_objective():
    one = solve_p_median(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=_BASELINE,
        k=1,
        time_limit_seconds=3.0,
    )
    two = solve_p_median(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=_BASELINE,
        k=2,
        time_limit_seconds=3.0,
    )
    # k=2 最优组合为候选0+候选1：10*10 + 1*20 + 1*30 = 150 < 340
    assert two.selected_indices == [0, 1] and two.objective_weight == pytest.approx(150.0, abs=0.01)
    assert two.objective_weight <= one.objective_weight

    capped = solve_p_median(
        demand_weights=_WEIGHTS,
        candidate_distances=_CANDIDATE_DISTANCES,
        baseline_distances=_BASELINE,
        k=10,
        time_limit_seconds=3.0,
    )
    assert capped.selected_indices == [0, 1, 2] and capped.summary()["selectedCount"] == 3


def test_invalid_inputs_and_empty_statuses():
    assert solve_p_median(demand_weights=[1.0], candidate_distances=[[1.0]], baseline_distances=[None], k=0).status == "INVALID_INPUT"
    assert solve_p_center(demand_weights=[1.0], candidate_distances=[[1.0]], baseline_distances=[None], k=0).status == "INVALID_INPUT"
    assert solve_p_median(demand_weights=[], candidate_distances=[], baseline_distances=[], k=1).status == "NO_DEMAND"
    assert solve_p_center(demand_weights=[0.0], candidate_distances=[[1.0]], baseline_distances=[None], k=1).status == "NO_DEMAND"
    assert solve_p_median(demand_weights=[1.0], candidate_distances=[[]], baseline_distances=[None], k=1).status == "NO_CANDIDATES"
    assert solve_p_center(demand_weights=[1.0], candidate_distances=[[]], baseline_distances=[None], k=1).status == "NO_CANDIDATES"


def test_deterministic_selection_for_same_input():
    kwargs = {"demand_weights": _WEIGHTS, "candidate_distances": _CANDIDATE_DISTANCES, "baseline_distances": _BASELINE, "k": 1, "time_limit_seconds": 3.0}
    first = solve_p_center(**kwargs)
    second = solve_p_center(**kwargs)
    assert first.selected_indices == second.selected_indices and first.objective_weight == second.objective_weight


def test_standalone_solver_section_returns_metrics_and_distinct_selections():
    from app.agent.graph.optimization_nodes import _run_standalone_walking_solvers

    matrix = {
        "weights": _WEIGHTS,
        "baselineDistancesMeters": _BASELINE,
        "candidateDistancesMeters": _CANDIDATE_DISTANCES,
    }
    section = _run_standalone_walking_solvers(matrix, 1, 2.0)
    assert section["pMedian"]["algorithmName"] == "P_MEDIAN_CP_SAT"
    assert section["pMedian"]["selectedIndices"] == [0]
    assert section["pMedian"]["objectiveValue"] == pytest.approx(340.0, abs=0.01)
    assert section["pCenter"]["algorithmName"] == "P_CENTER_CP_SAT"
    assert section["pCenter"]["selectedIndices"] == [1]
    assert section["pCenter"]["objectiveValue"] == pytest.approx(40.0, abs=0.01)
    assert "不替代主推荐" in section["note"]


def test_standalone_solver_section_handles_region_with_zero_demand_points():
    """小绘制区域可能没有任何需求锚点：矩阵行数为 0 但候选池非空，不得抛异常打断优化阶段。"""
    from app.agent.graph.optimization_selection import run_standalone_walking_solvers

    matrix = {
        "weights": [],
        "baselineDistancesMeters": [],
        "candidateDistancesMeters": [],
        "candidateCount": 4,
        "eligibleCandidates": [True, True, True, False],
    }
    section = run_standalone_walking_solvers(matrix, 2, 1.0, eligible_candidates=matrix["eligibleCandidates"])
    assert section["pMedian"]["status"] == "NO_DEMAND"
    assert section["pCenter"]["status"] == "NO_DEMAND"
    assert section["pMedian"]["candidateCount"] == 4
    assert section["pMedian"]["eligibleCandidateCount"] == 3
    assert section["pCenter"]["selectedIndices"] == []


def test_standalone_solver_section_skips_inconsistent_mask_instead_of_raising():
    from app.agent.graph.optimization_selection import run_standalone_walking_solvers

    matrix = {
        "weights": _WEIGHTS,
        "baselineDistancesMeters": _BASELINE,
        "candidateDistancesMeters": _CANDIDATE_DISTANCES,
        "candidateCount": len(_CANDIDATE_DISTANCES[0]),
    }
    section = run_standalone_walking_solvers(matrix, 1, 1.0, eligible_candidates=[True])
    assert section["pMedian"]["status"] == "SKIPPED" and section["pCenter"]["status"] == "SKIPPED"
    assert section["skippedReason"]
