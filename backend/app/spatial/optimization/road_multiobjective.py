"""路网优先的药店多目标选址模型（分层 CP-SAT）。

主目标与约束（全部是确定性的输入/输出，LLM 不参与）：
  1. max Σ_i w_i * x_i
     x_i <= Σ_{j: d_ij <= T} y_j      （增量路网覆盖；T=用户服务阈值）
  2. 在保持覆盖最优的前提下，min Σ_i Σ_j w_i (d_ij - b_i) z_ij
     z_ij <= y_j, Σ_j z_ij <= 1         （p-Median 的加权出行距离改善；仅对既有设施可算距离的需求）
  3. 在保持覆盖/平均距离最优的前提下，min D
     D >= b_i + Σ_j (d_ij - b_i) u_ij, u_ij <= y_j, Σ_j u_ij <= 1
                                         （p-Center：最小化最差路网出行距离）
  4. 在前面目标不劣化的前提下，最小化候选点两两“共同覆盖需求权重”
                                         （服务重叠/聚集惩罚；不是任意固定距离阈值）
  5. Σ_j y_j <= k，预算不超过用户请求/自动初始预算。

距离口径由调用方传入：路网模式使用 walking.py 的真实道路最短路（含吸附连接），
欧氏降级模式不会被本模块伪装成路网模式。无距离（None）的需求/候选不会被当作 0。
"""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from app.spatial.optimization.mclp import McplpSolution

ROAD_MULTI_OBJECTIVE_NAME = "ROAD_MULTI_OBJECTIVE_CP_SAT"
ROAD_MULTI_OBJECTIVE_VERSION = "1.0.0"
OBJECTIVE_STAGES = [
    "MAX_INCREMENTAL_ROAD_COVERAGE",
    "MIN_WEIGHTED_TRAVEL_DISTANCE",
    "MIN_WORST_TRAVEL_DISTANCE",
    "MIN_SERVICE_OVERLAP",
]


def _finite(value: Any) -> bool:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(float(value))


def _evaluate_distances(
    weights: list[float],
    baseline: list[float | None],
    candidate_distances: list[list[float | None]],
    selected: list[int],
    threshold: float,
) -> dict[str, Any]:
    after: list[float | None] = []
    for i, _w in enumerate(weights):
        vals: list[float] = []
        if i < len(baseline) and _finite(baseline[i]):
            vals.append(float(baseline[i]))  # type: ignore[arg-type]
        for j in selected:
            if i < len(candidate_distances) and j < len(candidate_distances[i]) and _finite(candidate_distances[i][j]):
                vals.append(float(candidate_distances[i][j]))  # type: ignore[arg-type]
        after.append(min(vals) if vals else None)
    total = float(sum(weights))
    base_valid = [i for i in range(len(weights)) if i < len(baseline) and _finite(baseline[i])]
    after_valid = [i for i in range(len(weights)) if i < len(after) and _finite(after[i])]
    baseline_cover = [i for i in base_valid if float(baseline[i]) <= threshold]  # type: ignore[arg-type]
    after_cover = [i for i in after_valid if float(after[i]) <= threshold]  # type: ignore[arg-type]
    base_weight = sum(float(weights[i]) for i in baseline_cover)
    after_weight = sum(float(weights[i]) for i in after_cover)

    def mean_worst(values: list[float | None]) -> tuple[float | None, float | None, float | None]:
        vals = [float(v) for v in values if _finite(v)]
        if not vals:
            return None, None, None
        return float(np.mean(vals)), float(np.max(vals)), float(np.percentile(vals, 90))

    # 仅在同一批“基线可算且新增后仍可算”的需求上比较均值/最差，避免新增连通需求
    # 拉高 after 均值造成“加店反而变差”的伪比较；新增可达需求单独披露。
    common_indices = [i for i in range(len(weights)) if _finite(baseline[i] if i < len(baseline) else None) and _finite(after[i] if i < len(after) else None)]
    newly_reachable = [i for i in range(len(weights)) if not _finite(baseline[i] if i < len(baseline) else None) and _finite(after[i] if i < len(after) else None)]
    b_mean, b_worst, b_p90 = mean_worst([baseline[i] if i < len(baseline) else None for i in common_indices])
    a_mean, a_worst, a_p90 = mean_worst([after[i] if i < len(after) else None for i in common_indices])
    new_cover_weight = 0.0
    overlap_weight = 0.0
    for i in range(len(weights)):
        if any(i < len(candidate_distances) and j < len(candidate_distances[i]) and _finite(candidate_distances[i][j]) and float(candidate_distances[i][j]) <= threshold for j in selected):  # type: ignore[arg-type]
            w = float(weights[i])
            new_cover_weight += w
            if i in baseline_cover:
                overlap_weight += w
    return {
        "selectedCount": len(selected),
        "baselineCoveredWeight": round(base_weight, 6),
        "afterCoveredWeight": round(after_weight, 6),
        "incrementalCoveredWeight": round(after_weight - base_weight, 6),
        "baselineCoverageRatio": round(base_weight / total, 6) if total > 0 else 0.0,
        "afterCoverageRatio": round(after_weight / total, 6) if total > 0 else 0.0,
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
        "overlapWithExistingRatio": round(overlap_weight / new_cover_weight, 6) if new_cover_weight > 0 else None,
        "afterDistancesMeters": [round(v, 3) if v is not None else None for v in after],
    }


def solve_road_multiobjective(
    *,
    demand_weights: list[float],
    baseline_distances: list[float | None],
    candidate_distances: list[list[float | None]],
    threshold_meters: float,
    k: int,
    candidate_candidate_distances: list[list[float | None]] | None = None,
    time_limit_seconds: float = 5.0,
    allow_travel_only: bool = True,
    eligible_candidates: list[bool] | None = None,
) -> McplpSolution:
    from ortools.sat.python import cp_model

    n_demand = len(demand_weights)
    n_candidates = max((len(row) for row in candidate_distances), default=0)
    weights = [max(0.0, float(w)) if _finite(w) else 0.0 for w in demand_weights]
    baseline = [float(d) if _finite(d) else None for d in baseline_distances]
    baseline = (baseline + [None] * n_demand)[:n_demand]
    cd: list[list[float | None]] = []
    for i in range(n_demand):
        row = candidate_distances[i] if i < len(candidate_distances) else []
        cd.append([float(d) if _finite(d) else None for d in (row + [None] * n_candidates)[:n_candidates]])
    threshold = float(threshold_meters)
    status_base = {
        "candidate_count": n_candidates,
        "demand_count": n_demand,
        "k": int(k),
        "algorithm_name": ROAD_MULTI_OBJECTIVE_NAME,
        "algorithm_version": ROAD_MULTI_OBJECTIVE_VERSION,
    }
    if k <= 0:
        return McplpSolution(status="INVALID_INPUT", objective_weight=0.0, message="设施数量 k 必须大于 0", **status_base)
    if n_demand == 0:
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有需求代理点", **status_base)
    if n_candidates == 0:
        return McplpSolution(status="NO_CANDIDATES", objective_weight=0.0, message="没有满足硬约束的候选点", **status_base)

    weights_scale = 1_000_000
    int_weights = [max(0, int(round(w * weights_scale))) for w in weights]
    baseline_covered = [baseline[i] is not None and float(baseline[i]) <= threshold for i in range(n_demand)]  # type: ignore[arg-type]
    covering: list[list[int]] = [[] for _ in range(n_demand)]
    for i in range(n_demand):
        for j in range(n_candidates):
            d = cd[i][j]
            if d is not None and d <= threshold:
                covering[i].append(j)
    positive_unmet = [i for i, w in enumerate(int_weights) if w > 0 and not baseline_covered[i]]
    coverage_gain_possible = any(covering[i] for i in positive_unmet)
    distance_gain_possible = False
    for i, w in enumerate(int_weights):
        if w <= 0 or baseline[i] is None:
            continue
        for d in cd[i]:
            if d is not None and d < float(baseline[i]) - 1e-9:
                distance_gain_possible = True
                break
        if distance_gain_possible:
            break
    if not coverage_gain_possible and not distance_gain_possible:
        all_covered = all(bool(baseline_covered[i]) for i in range(n_demand) if int_weights[i] > 0)
        if all_covered:
            return McplpSolution(
                status="NO_UNMET_DEMAND",
                objective_weight=0.0,
                message="现状需求点路网覆盖已达服务阈值，且候选点不能改善任何需求点的路网出行距离；没有新增需求",
                **status_base,
            )
        return McplpSolution(
            status="NO_COVERAGE_GAIN",
            objective_weight=0.0,
            message="存在未满足需求，但候选点无法吸附到路网或在服务阈值内没有可达需求链接；未选择候选点",
            **status_base,
        )
    if not allow_travel_only and not coverage_gain_possible:
        # For an AUTO-estimated budget with all coverage measures already 100%, a
        # travel-distance-only improvement is not a new coverage need. Keep explicit
        # user requests unaffected (default allow_travel_only=True).
        return McplpSolution(
            status="NO_UNMET_DEMAND",
            objective_weight=0.0,
            message="现状需求点已全部达到服务阈值；自动化预算不将出行距离的小幅改善作为推荐新增的理由",
            **status_base,
        )

    deadline = time.monotonic() + max(0.1, float(time_limit_seconds))
    started = time.monotonic()
    stages_done: list[str] = []
    stage_selections: dict[str, list[int]] = {}
    timed_out_stage = False

    def remaining() -> float:
        return max(0.01, deadline - time.monotonic())

    def time_for(stage_left: int) -> float:
        return max(0.03, remaining() / max(1, stage_left))

    def solver_for(seconds: float) -> Any:
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = float(seconds)
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 0
        return solver

    def status_text(code: int) -> str:
        if code == cp_model.OPTIMAL:
            return "OPTIMAL"
        if code == cp_model.FEASIBLE:
            return "FEASIBLE"
        if code == cp_model.INFEASIBLE:
            return "INFEASIBLE"
        if code == cp_model.MODEL_INVALID:
            return "MODEL_INVALID"
        return "TIMEOUT"

    model = cp_model.CpModel()
    y = [model.NewBoolVar(f"y_{j}") for j in range(n_candidates)]
    if eligible_candidates is not None:
        if len(eligible_candidates) != n_candidates:
            raise ValueError(f"eligible_candidates length {len(eligible_candidates)} != candidate count {n_candidates}")
        for j, is_eligible in enumerate(eligible_candidates):
            if not is_eligible:
                model.Add(y[j] == 0)
    if n_candidates:
        model.Add(sum(y) <= int(k))
    cov_terms: list[Any] = []
    cov_vars: list[Any] = []
    for i in positive_unmet:
        covers = covering[i]
        if not covers:
            continue
        x = model.NewBoolVar(f"cov_{i}")
        model.Add(x <= sum(y[j] for j in covers))
        cov_terms.append(int_weights[i] * x)
        cov_vars.append(x)
    cov_expr = sum(cov_terms) if cov_terms else 0

    chosen: list[int] = []

    def remember(solver: Any) -> None:
        nonlocal chosen
        chosen = [j for j in range(n_candidates) if solver.Value(y[j]) == 1]

    def run_stage(objective: Any, seconds: float) -> tuple[str, Any]:
        solver = solver_for(seconds)
        if objective is None:
            model.Minimize(0)
        elif isinstance(objective, tuple) and objective[0] == "max":
            model.Maximize(objective[1])
        else:
            model.Minimize(objective)
        code = solver.Solve(model)
        return status_text(code), solver

    # Stage 1: MCLP coverage optimum.
    if cov_terms:
        st, s1 = run_stage(("max", cov_expr), time_for(4))
        if st not in ("OPTIMAL", "FEASIBLE"):
            return McplpSolution(
                status=st,
                objective_weight=0.0,
                solve_time_ms=(time.monotonic() - started) * 1000,
                wall_time_seconds=time.monotonic() - started,
                message="路网多目标模型在主覆盖阶段未找到可行解",
                **status_base,
            )
        best_cov = int(round(s1.ObjectiveValue()))
        remember(s1)
        stage_selections[OBJECTIVE_STAGES[0]] = [j for j in range(n_candidates) if s1.Value(y[j]) == 1]
        stages_done.append(OBJECTIVE_STAGES[0])
        stage_status = st
        if st == "FEASIBLE":
            timed_out_stage = True
        if cov_vars:
            model.Add(cov_expr >= best_cov)
    else:
        best_cov = 0
        stage_status = "OPTIMAL"

    # Stage 2: weighted travel distance (p-Median surrogate), only negative deltas are useful.
    cost_scale = 1000
    cost_terms: list[Any] = []
    for i in range(n_demand):
        if int_weights[i] <= 0 or baseline[i] is None:
            continue
        base = float(baseline[i])  # type: ignore[arg-type]
        zs: list[Any] = []
        for j, d in enumerate(cd[i]):
            if d is None:
                continue
            delta = float(d) - base
            if delta >= -1e-9:
                continue
            z = model.NewBoolVar(f"z_{i}_{j}")
            model.Add(z <= y[j])
            zs.append(z)
            cost_terms.append(int(round(float(weights[i]) * delta * cost_scale)) * z)
        if zs:
            model.Add(sum(zs) <= 1)
    cost_expr = sum(cost_terms) if cost_terms else 0
    st, s2 = run_stage(cost_expr if cost_terms else None, time_for(3))
    if st in ("OPTIMAL", "FEASIBLE"):
        remember(s2)
        stage_selections[OBJECTIVE_STAGES[1]] = [j for j in range(n_candidates) if s2.Value(y[j]) == 1]
        best_cost = int(round(s2.ObjectiveValue())) if cost_terms else 0
        stages_done.append(OBJECTIVE_STAGES[1])
        stage_status = st
        if st == "FEASIBLE":
            timed_out_stage = True
        if cost_terms:
            model.Add(cost_expr == best_cost)
    elif st == "INFEASIBLE":
        return McplpSolution(
            status="INFEASIBLE",
            objective_weight=best_cov / weights_scale,
            solve_time_ms=(time.monotonic() - started) * 1000,
            wall_time_seconds=time.monotonic() - started,
            message="路网多目标模型在 p-Median 阶段不可行",
            **status_base,
        )
    else:
        best_cost = 0
        timed_out_stage = True

    # Stage 3: p-Center (worst valid baseline travel distance), lexicographic after mean distance.
    finite_baselines = [d for d in baseline if d is not None and _finite(d)]
    best_worst: int | None = None
    if finite_baselines and remaining() > 0.04:
        max_dist_scaled = max(
            [int(round(float(d) * 1000)) for d in finite_baselines]
            + [int(round(float(d) * 1000)) for row in cd for d in row if d is not None and _finite(d)]
            + [1000]
        )
        D = model.NewIntVar(0, max_dist_scaled, "worst_travel_m")
        for i in range(n_demand):
            base = baseline[i]
            if not _finite(base):
                continue
            base_s = int(round(float(base) * 1000))
            us: list[tuple[Any, int]] = []
            for j, d in enumerate(cd[i]):
                if d is None or not _finite(d):
                    continue
                ds = int(round(float(d) * 1000))
                if ds >= base_s:
                    continue
                u = model.NewBoolVar(f"u_{i}_{j}")
                model.Add(u <= y[j])
                us.append((u, ds - base_s))
            if us:
                model.Add(sum(u for u, _ in us) <= 1)
                model.Add(D >= base_s + sum(delta * u for u, delta in us))
            else:
                model.Add(D >= base_s)
        model.Minimize(D)
        st, s3 = run_stage(D, time_for(2))
        if st in ("OPTIMAL", "FEASIBLE"):
            remember(s3)
            stage_selections[OBJECTIVE_STAGES[2]] = [j for j in range(n_candidates) if s3.Value(y[j]) == 1]
            best_worst = int(round(s3.ObjectiveValue()))
            stages_done.append(OBJECTIVE_STAGES[2])
            stage_status = st
            if st == "FEASIBLE":
                timed_out_stage = True
            model.Add(D <= best_worst)
        else:
            timed_out_stage = True

    # Stage 4: overlap penalty among equal-coverage / equal-cost / equal-worst solutions.
    overlap_terms: list[Any] = []
    for j in range(n_candidates):
        for other in range(j + 1, n_candidates):
            shared = 0
            for i in range(n_demand):
                if int_weights[i] > 0 and j in covering[i] and other in covering[i]:
                    shared += int_weights[i]
            if shared > 0:
                p = model.NewBoolVar(f"pair_{j}_{other}")
                model.Add(p >= y[j] + y[other] - 1)
                overlap_terms.append(shared * p)
    if overlap_terms and remaining() > 0.04:
        st, s4 = run_stage(sum(overlap_terms), time_for(1))
        if st in ("OPTIMAL", "FEASIBLE"):
            remember(s4)
            stage_selections[OBJECTIVE_STAGES[3]] = [j for j in range(n_candidates) if s4.Value(y[j]) == 1]
            stages_done.append(OBJECTIVE_STAGES[3])
            stage_status = st
            if st == "FEASIBLE":
                timed_out_stage = True
        else:
            timed_out_stage = True

    selected = sorted({int(j) for j in chosen if 0 <= int(j) < n_candidates})
    eval_metrics = _evaluate_distances(weights, baseline, cd, selected, threshold)
    objective_weight = float(eval_metrics["incrementalCoveredWeight"])
    status = "FEASIBLE" if timed_out_stage or stage_status == "FEASIBLE" else "OPTIMAL"
    elapsed = time.monotonic() - started
    extra = {
        "model": "ROAD_MULTI_OBJECTIVE_CP_SAT",
        "algorithm": "LEXICOGRAPHIC_MCLP_PMEDIAN_PCENTER_DISPERSION",
        "analysisMode": "WALKING_NETWORK",
        "objectiveStages": OBJECTIVE_STAGES,
        "stagesCompleted": stages_done,
        "stageSelections": stage_selections,
        "objectiveBreakdown": eval_metrics,
        "incrementalCoveredWeight": eval_metrics["incrementalCoveredWeight"],
        "meanTravelImprovementMeters": eval_metrics["meanTravelImprovementMeters"],
        "worstTravelImprovementMeters": eval_metrics["worstTravelImprovementMeters"],
        "objectiveUnit": "阶段1主目标为增量路网覆盖的代理需求权重；若 objectiveValue=0 但实际选出候选，说明收益来自后续 p-Median/p-Center 出行距离改善，详见 objectiveBreakdown/selectedEvaluation",
        "requestedFacilityCount": int(k),
        "candidateShortfall": max(0, int(k) - n_candidates),
        "selectionShortfall": max(0, int(k) - len(selected)),
        "coverageLinks": int(sum(len(row) for row in covering)),
        "note": "分层字典序：路网覆盖优先，其次加权出行距离，再次最差出行距离，最后服务重叠；不以固定距离阈值制造分散。候选/距离缺失不填0。",
    }
    constraints = {
        "selectionBudget": "sum_j y_j <= k",
        "coverageLinkThresholdMeters": threshold,
        "coverageObjective": "incremental walking-network covered demand proxy weight",
        "meanDistanceObjective": "weighted delta to baseline walking distance (p-Median surrogate)",
        "worstDistanceObjective": "minimize maximum nearest-facility walking distance (p-Center)",
        "overlapObjective": "minimize shared covered demand weight among selected candidate pairs",
        "stageStatus": stage_status,
        "distanceMissingTreatment": "None = unsnapped/unreachable; excluded from that distance objective and separately disclosed, never treated as 0",
    }
    return McplpSolution(
        status=status,
        objective_weight=round(objective_weight, 6),
        selected_indices=selected,
        solve_time_ms=elapsed * 1000,
        wall_time_seconds=elapsed,
        gap=None,
        solver_status_raw=stage_status,
        message=(
            "路网多目标模型按分层目标求得可行解"
            if status == "FEASIBLE"
            else "路网多目标模型按分层目标求得最优解：优先增量路网覆盖，其次加权出行距离、最差出行距离和服务重叠"
        ),
        k=int(k),
        candidate_count=n_candidates,
        demand_count=n_demand,
        demand_covered_count=int(eval_metrics["afterCoveredWeight"] > 0),
        constraints=constraints,
        extra=extra,
        algorithm_name=ROAD_MULTI_OBJECTIVE_NAME,
        algorithm_version=ROAD_MULTI_OBJECTIVE_VERSION,
    )


__all__ = [
    "OBJECTIVE_STAGES",
    "ROAD_MULTI_OBJECTIVE_NAME",
    "ROAD_MULTI_OBJECTIVE_VERSION",
    "solve_road_multiobjective",
]
