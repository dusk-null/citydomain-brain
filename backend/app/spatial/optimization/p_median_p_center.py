"""独立 p-Median / p-Center 选址求解器（OR-Tools CP-SAT）。

与任务主模型的分层字典序不同，本模块实现两个标准选址模型，可在同一距离矩阵上单独求解：

p-Median（最小化加权出行距离）::

    min  Σ_i w_i * d_i,    d_i = min( b_i, min_{j: y_j=1} c_ij )
    s.t. Σ_j y_j <= k

p-Center（最小化最差出行距离）::

    min  D
    s.t. D >= b_i + Σ_j (c_ij - b_i) z_ij    （基线可达需求）
         D >= Σ_j c_ij z_ij                  （基线不可达需求）
         Σ_j z_ij <= 1,  z_ij <= y_j,  Σ_j y_j <= k

口径约定（与 walking.py 距离矩阵一致）：
- 距离为路网阻抗（米），缺失 None 表示未吸附或路网不可达，**不当作 0**；
- 既有设施固定开放，b_i 为既有设施到需求 i 的基线距离（缺失表示现状不可达）；
- 对基线不可达的正权重需求，先最大化可达权重（分层字典序），再优化距离/最差距离；
- 目标最优后，在不劣化的前提下尽量用满 k 个设施（标准“p 个设施”语义，受候选数量限制）；
- 返回 ``McplpSolution`` 兼容结构，额外字段在 ``summary()`` 中随 ``extra`` 展开。
"""

from __future__ import annotations

import math
import time
from typing import Any

from app.spatial.optimization.mclp import McplpSolution

P_MEDIAN_ALGORITHM_NAME = "P_MEDIAN_CP_SAT"
P_CENTER_ALGORITHM_NAME = "P_CENTER_CP_SAT"
P_MEDIAN_VERSION = "1.0.0"
P_CENTER_VERSION = "1.0.0"

_WEIGHT_SCALE = 10_000
_DISTANCE_SCALE = 100


def _finite(value: Any) -> bool:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(float(value))


def _prepare(
    demand_weights: list[float],
    candidate_distances: list[list[float | None]],
    baseline_distances: list[float | None] | None,
) -> tuple[list[float], list[float | None], list[list[float | None]], int, int]:
    n_demand = len(demand_weights)
    n_candidates = max((len(row) for row in candidate_distances), default=0)
    weights = [max(0.0, float(w)) if _finite(w) else 0.0 for w in demand_weights]
    raw_baseline = list(baseline_distances or [])
    baseline: list[float | None] = []
    for i in range(n_demand):
        value = raw_baseline[i] if i < len(raw_baseline) else None
        baseline.append(float(value) if _finite(value) and float(value) >= 0 else None)
    cd: list[list[float | None]] = []
    for i in range(n_demand):
        raw_row = list(candidate_distances[i]) if i < len(candidate_distances) else []
        row = [float(v) if _finite(v) and float(v) >= 0 else None for v in raw_row]
        if len(row) < n_candidates:
            row = row + [None] * (n_candidates - len(row))
        cd.append(row[:n_candidates])
    return weights, baseline, cd, n_demand, n_candidates


def _nearest_distances(
    weights: list[float],
    baseline: list[float | None],
    cd: list[list[float | None]],
    selected: list[int],
) -> list[float | None]:
    after: list[float | None] = []
    for i, _w in enumerate(weights):
        vals: list[float] = []
        if i < len(baseline) and baseline[i] is not None:
            vals.append(float(baseline[i]))
        for j in selected:
            if i < len(cd) and j < len(cd[i]) and cd[i][j] is not None:
                vals.append(float(cd[i][j]))
        after.append(min(vals) if vals else None)
    return after


def _evaluate_selection(
    weights: list[float],
    baseline: list[float | None],
    cd: list[list[float | None]],
    selected: list[int],
) -> dict[str, Any]:
    after = _nearest_distances(weights, baseline, cd, selected)
    total_weight = float(sum(weights))
    served = [(i, float(after[i])) for i in range(len(weights)) if weights[i] > 0 and after[i] is not None]
    unserved = [i for i in range(len(weights)) if weights[i] > 0 and after[i] is None]
    served_weight = sum(weights[i] for i, _ in served)
    weighted_sum = sum(weights[i] * dist for i, dist in served)
    finite_dists = [dist for _, dist in served]
    baseline_served = [float(baseline[i]) for i in range(len(weights)) if weights[i] > 0 and baseline[i] is not None]
    baseline_weighted = sum(weights[i] * float(baseline[i]) for i in range(len(weights)) if weights[i] > 0 and baseline[i] is not None)
    return {
        "selectedIndices": list(selected),
        "selectedCount": len(selected),
        "nearestDistances": after,
        "totalPositiveWeight": round(total_weight, 6),
        "servedDemandWeight": round(served_weight, 6),
        "unservedDemandWeight": round(sum(weights[i] for i in unserved), 6),
        "unservedDemandCount": len(unserved),
        "weightedTravelMeters": round(weighted_sum, 3),
        "meanTravelMeters": round(weighted_sum / served_weight, 3) if served_weight > 0 else None,
        "worstTravelMeters": round(max(finite_dists), 3) if finite_dists else None,
        "baselineWeightedTravelMeters": round(baseline_weighted, 3),
        "baselineMeanTravelMeters": round(baseline_weighted / served_weight, 3) if served_weight > 0 and baseline_served else None,
        "baselineWorstTravelMeters": round(max(baseline_served), 3) if baseline_served else None,
    }


def _new_solver(seconds: float) -> Any:
    from ortools.sat.python import cp_model

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.02, float(seconds))
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    return solver


def _status_text(code: int) -> str:
    from ortools.sat.python import cp_model

    if code == cp_model.OPTIMAL:
        return "OPTIMAL"
    if code == cp_model.FEASIBLE:
        return "FEASIBLE"
    if code == cp_model.INFEASIBLE:
        return "INFEASIBLE"
    if code == cp_model.MODEL_INVALID:
        return "MODEL_INVALID"
    return "TIMEOUT"


def _common_links(
    int_w: list[int],
    b_int: list[int | None],
    c_int: list[list[int | None]],
    positive: list[int],
    n_candidates: int,
) -> dict[int, list[int]]:
    return {
        i: [j for j in range(n_candidates) if c_int[i][j] is not None and (b_int[i] is None or c_int[i][j] < b_int[i])]
        for i in positive
    }


def solve_p_median(
    *,
    demand_weights: list[float],
    candidate_distances: list[list[float | None]],
    k: int,
    baseline_distances: list[float | None] | None = None,
    time_limit_seconds: float = 5.0,
) -> McplpSolution:
    """标准 p-Median：开放 k 个候选点（既有设施固定）使加权平均出行距离最小。"""
    from ortools.sat.python import cp_model

    weights, baseline, cd, n_demand, n_candidates = _prepare(demand_weights, candidate_distances, baseline_distances)
    status_base = {"candidate_count": n_candidates, "demand_count": n_demand, "k": int(k)}
    if k <= 0:
        return McplpSolution(status="INVALID_INPUT", objective_weight=0.0, message="设施数量 k 必须大于 0", **status_base)
    if n_demand == 0:
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有需求代理点", **status_base)
    if n_candidates == 0:
        return McplpSolution(status="NO_CANDIDATES", objective_weight=0.0, message="没有满足硬约束的候选点", **status_base)
    if not any(w > 0 for w in weights):
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有正权重需求代理点", **status_base)

    int_w = [int(round(w * _WEIGHT_SCALE)) for w in weights]
    b_int = [int(round(b * _DISTANCE_SCALE)) if b is not None else None for b in baseline]
    c_int = [[int(round(d * _DISTANCE_SCALE)) if d is not None else None for d in row] for row in cd]
    positive = [i for i in range(n_demand) if int_w[i] > 0]
    links = _common_links(int_w, b_int, c_int, positive, n_candidates)
    if not any(links.values()):
        baseline_all_finite = all(b_int[i] is not None for i in positive)
        return McplpSolution(
            status="NO_IMPROVEMENT" if baseline_all_finite else "NO_REACHABLE_CANDIDATE",
            objective_weight=0.0,
            message=(
                "候选点都不能降低任何正权重需求点的路网出行距离（候选与需求之间无可达路径或距离不优于现状），未选出设施"
                if baseline_all_finite
                else "存在现状不可达的正权重需求，但候选点在路网上与任何正权重需求都不可达，未选出设施"
            ),
            **status_base,
        )

    model = cp_model.CpModel()
    y = [model.NewBoolVar(f"y_{j}") for j in range(n_candidates)]
    model.Add(sum(y) <= int(k))
    cost_terms: list[Any] = []
    reached_terms: list[Any] = []
    for i in positive:
        js = links[i]
        if not js:
            continue
        zs: list[Any] = []
        for j in js:
            z = model.NewBoolVar(f"z_{i}_{j}")
            model.Add(z <= y[j])
            if b_int[i] is None:
                cost_terms.append(int_w[i] * c_int[i][j] * z)
            else:
                cost_terms.append(int_w[i] * (c_int[i][j] - b_int[i]) * z)
            zs.append(z)
        model.Add(sum(zs) <= 1)
        if b_int[i] is None:
            reached = model.NewBoolVar(f"r_{i}")
            model.Add(reached <= sum(zs))
            reached_terms.append(int_w[i] * reached)

    deadline = time.monotonic() + max(0.05, float(time_limit_seconds))
    started = time.monotonic()
    stages_done: list[str] = []
    stage_status = "OPTIMAL"
    timed_out = False
    last_solver: Any = None
    chosen: list[int] = []

    def remaining() -> float:
        return max(0.01, deadline - time.monotonic())

    def run(objective: Any, seconds: float) -> tuple[str, Any]:
        nonlocal last_solver
        solver = _new_solver(seconds)
        if isinstance(objective, tuple) and objective[0] == "max":
            model.Maximize(objective[1])
        else:
            model.Minimize(objective)
        status = _status_text(solver.Solve(model))
        if status in ("OPTIMAL", "FEASIBLE"):
            last_solver = solver
        return status, solver

    def remember() -> None:
        nonlocal chosen
        if last_solver is not None:
            chosen = [j for j in range(n_candidates) if last_solver.Value(y[j]) == 1]

    # Stage 1: 先最大化现状不可达需求的可达权重（不把不可达当 0）。
    if reached_terms:
        st, s = run(("max", sum(reached_terms)), remaining() * 0.35)
        if st not in ("OPTIMAL", "FEASIBLE"):
            return McplpSolution(
                status=st,
                objective_weight=0.0,
                solve_time_ms=(time.monotonic() - started) * 1000,
                wall_time_seconds=time.monotonic() - started,
                message="p-Median 模型在可达权重阶段未找到可行解",
                **status_base,
            )
        remember()
        stages_done.append("MAX_REACHABLE_WEIGHT")
        stage_status = st
        model.Add(sum(reached_terms) >= int(round(s.ObjectiveValue())))
        if st == "FEASIBLE":
            timed_out = True

    # Stage 2: 最小化加权出行距离（负增量 + 不可达需求的服务距离）。
    if cost_terms:
        st, s = run(sum(cost_terms), remaining() * 0.6)
        if st == "INFEASIBLE":
            return McplpSolution(
                status="INFEASIBLE",
                objective_weight=0.0,
                solve_time_ms=(time.monotonic() - started) * 1000,
                wall_time_seconds=time.monotonic() - started,
                message="p-Median 模型在加权距离阶段不可行",
                **status_base,
            )
        if st not in ("OPTIMAL", "FEASIBLE"):
            timed_out = True
        else:
            remember()
            stages_done.append("MIN_WEIGHTED_TRAVEL_DISTANCE")
            stage_status = "FEASIBLE" if timed_out else st
            model.Add(sum(cost_terms) <= int(round(s.ObjectiveValue())))
            if st == "FEASIBLE":
                timed_out = True

    # Stage 3: 不劣化目标的前提下尽量用满 k 个设施（标准 p 个设施语义）。
    st, s = run(("max", sum(y)), remaining() * 0.25)
    if st in ("OPTIMAL", "FEASIBLE"):
        remember()
        stages_done.append("FILL_FACILITY_BUDGET")
        stage_status = "OPTIMAL" if (st == "OPTIMAL" and not timed_out) else "FEASIBLE"
        if st == "FEASIBLE":
            timed_out = True
    else:
        timed_out = True
        remember()

    selected = sorted({int(j) for j in chosen if 0 <= int(j) < n_candidates})
    if not selected:
        return McplpSolution(
            status="TIMEOUT",
            objective_weight=0.0,
            solve_time_ms=(time.monotonic() - started) * 1000,
            wall_time_seconds=time.monotonic() - started,
            message="p-Median 模型在时间限制内未找到可行解",
            **status_base,
        )
    evald = _evaluate_selection(weights, baseline, cd, selected)
    elapsed = time.monotonic() - started
    status = "FEASIBLE" if timed_out or stage_status == "FEASIBLE" else "OPTIMAL"
    extra = {
        "model": "P_MEDIAN_CP_SAT",
        "solver": "Google OR-Tools CP-SAT",
        "algorithm": "STANDARD_P_MEDIAN",
        "objective": "min Σ_i w_i * d_i（d_i 为既有设施与选中设施中最近的路网阻抗距离）",
        "objectiveUnit": "需求代理权重·米（加权出行距离）",
        "stagesCompleted": stages_done,
        "weightScale": _WEIGHT_SCALE,
        "distanceScale": _DISTANCE_SCALE,
        "weightedTravelMeters": evald["weightedTravelMeters"],
        "meanTravelMeters": evald["meanTravelMeters"],
        "worstTravelMeters": evald["worstTravelMeters"],
        "servedDemandWeight": evald["servedDemandWeight"],
        "unservedDemandWeight": evald["unservedDemandWeight"],
        "unservedDemandCount": evald["unservedDemandCount"],
        "baselineWeightedTravelMeters": evald["baselineWeightedTravelMeters"],
        "baselineMeanTravelMeters": evald["baselineMeanTravelMeters"],
        "note": "标准 p-Median 精确模型；既有设施固定开放，仅在对需求有改善的候选上建分配变量；不可达需求先最大化可达权重再优化距离，缺失距离不当作 0。",
    }
    constraints = {
        "facilityBudget": "sum_j y_j <= k",
        "assignment": "z_ij <= y_j, sum_j z_ij <= 1",
        "distanceMissingTreatment": "None=未吸附或不可达，不当作 0；仅通过可达权重阶段与披露处理",
        "timeLimitSeconds": float(time_limit_seconds),
    }
    return McplpSolution(
        status=status,
        objective_weight=float(evald["weightedTravelMeters"]),
        selected_indices=selected,
        solve_time_ms=elapsed * 1000,
        wall_time_seconds=elapsed,
        gap=None,
        solver_status_raw=stage_status,
        message=("p-Median 独立模型在时间限制内求得可行解（未证明最优）" if status == "FEASIBLE" else "p-Median 独立模型已证明为当前距离矩阵下的最优解"),
        k=int(k),
        candidate_count=n_candidates,
        demand_count=n_demand,
        demand_covered_count=int(evald["servedDemandWeight"] > 0),
        constraints=constraints,
        extra=extra,
        algorithm_name=P_MEDIAN_ALGORITHM_NAME,
        algorithm_version=P_MEDIAN_VERSION,
    )


def solve_p_center(
    *,
    demand_weights: list[float],
    candidate_distances: list[list[float | None]],
    k: int,
    baseline_distances: list[float | None] | None = None,
    time_limit_seconds: float = 5.0,
) -> McplpSolution:
    """标准 p-Center：开放 k 个候选点（既有设施固定）使最差最近设施出行距离最小。"""
    from ortools.sat.python import cp_model

    weights, baseline, cd, n_demand, n_candidates = _prepare(demand_weights, candidate_distances, baseline_distances)
    status_base = {"candidate_count": n_candidates, "demand_count": n_demand, "k": int(k)}
    if k <= 0:
        return McplpSolution(status="INVALID_INPUT", objective_weight=0.0, message="设施数量 k 必须大于 0", **status_base)
    if n_demand == 0:
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有需求代理点", **status_base)
    if n_candidates == 0:
        return McplpSolution(status="NO_CANDIDATES", objective_weight=0.0, message="没有满足硬约束的候选点", **status_base)
    if not any(w > 0 for w in weights):
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有正权重需求代理点", **status_base)

    int_w = [int(round(w * _WEIGHT_SCALE)) for w in weights]
    b_int = [int(round(b * _DISTANCE_SCALE)) if b is not None else None for b in baseline]
    c_int = [[int(round(d * _DISTANCE_SCALE)) if d is not None else None for d in row] for row in cd]
    positive = [i for i in range(n_demand) if int_w[i] > 0]
    links = _common_links(int_w, b_int, c_int, positive, n_candidates)
    if not any(links.values()):
        baseline_all_finite = all(b_int[i] is not None for i in positive)
        return McplpSolution(
            status="NO_IMPROVEMENT" if baseline_all_finite else "NO_REACHABLE_CANDIDATE",
            objective_weight=0.0,
            message=(
                "候选点都不能改善任何正权重需求点的最差路网出行距离（无可达路径或距离不优于现状），未选出设施"
                if baseline_all_finite
                else "存在现状不可达的正权重需求，但候选点在路网上与任何正权重需求都不可达，未选出设施"
            ),
            **status_base,
        )

    upper = max([v for v in b_int if v is not None] + [v for row in c_int for v in row if v is not None] + [1])
    model = cp_model.CpModel()
    y = [model.NewBoolVar(f"y_{j}") for j in range(n_candidates)]
    model.Add(sum(y) <= int(k))
    d_var = model.NewIntVar(0, upper, "worst_distance")
    reached_terms: list[Any] = []
    for i in positive:
        js = links[i]
        base = b_int[i]
        if base is None:
            if not js:
                continue
            zs: list[Any] = []
            for j in js:
                z = model.NewBoolVar(f"z_{i}_{j}")
                model.Add(z <= y[j])
                zs.append(z)
            model.Add(sum(zs) <= 1)
            reached = model.NewBoolVar(f"r_{i}")
            model.Add(reached <= sum(zs))
            reached_terms.append(int_w[i] * reached)
            model.Add(d_var >= sum(c_int[i][j] * zs[pos] for pos, j in enumerate(js)))
        else:
            if not js:
                model.Add(d_var >= base)
                continue
            zs = []
            deltas: list[Any] = []
            for j in js:
                z = model.NewBoolVar(f"z_{i}_{j}")
                model.Add(z <= y[j])
                zs.append(z)
                deltas.append((c_int[i][j] - base) * z)
            model.Add(sum(zs) <= 1)
            model.Add(d_var >= base + sum(deltas))

    deadline = time.monotonic() + max(0.05, float(time_limit_seconds))
    started = time.monotonic()
    stages_done: list[str] = []
    stage_status = "OPTIMAL"
    timed_out = False
    last_solver: Any = None
    chosen: list[int] = []

    def remaining() -> float:
        return max(0.01, deadline - time.monotonic())

    def run(objective: Any, seconds: float) -> tuple[str, Any]:
        nonlocal last_solver
        solver = _new_solver(seconds)
        if isinstance(objective, tuple) and objective[0] == "max":
            model.Maximize(objective[1])
        else:
            model.Minimize(objective)
        code = solver.Solve(model)
        status = _status_text(code)
        if status in ("OPTIMAL", "FEASIBLE"):
            last_solver = solver
        return status, solver

    def remember() -> None:
        nonlocal chosen
        if last_solver is not None:
            chosen = [j for j in range(n_candidates) if last_solver.Value(y[j]) == 1]

    # Stage 1: 先最大化现状不可达需求的可达权重。
    if reached_terms:
        st, s = run(("max", sum(reached_terms)), remaining() * 0.3)
        if st not in ("OPTIMAL", "FEASIBLE"):
            return McplpSolution(
                status=st,
                objective_weight=0.0,
                solve_time_ms=(time.monotonic() - started) * 1000,
                wall_time_seconds=time.monotonic() - started,
                message="p-Center 模型在可达权重阶段未找到可行解",
                **status_base,
            )
        remember()
        stages_done.append("MAX_REACHABLE_WEIGHT")
        stage_status = st
        model.Add(sum(reached_terms) >= int(round(s.ObjectiveValue())))
        if st == "FEASIBLE":
            timed_out = True

    # Stage 2: 最小化最差最近设施距离 D。
    st, s = run(d_var, remaining() * 0.55)
    if st == "INFEASIBLE":
        return McplpSolution(
            status="INFEASIBLE",
            objective_weight=0.0,
            solve_time_ms=(time.monotonic() - started) * 1000,
            wall_time_seconds=(time.monotonic() - started),
            message="p-Center 模型在最差距离阶段不可行",
            **status_base,
        )
    if st in ("OPTIMAL", "FEASIBLE"):
        remember()
        stages_done.append("MIN_WORST_TRAVEL_DISTANCE")
        stage_status = "FEASIBLE" if timed_out else st
        model.Add(d_var <= int(round(s.ObjectiveValue())))
        if st == "FEASIBLE":
            timed_out = True
    else:
        timed_out = True

    # Stage 3: 不劣化最差距离的前提下尽量用满 k 个设施。
    st, s = run(("max", sum(y)), remaining() * 0.25)
    if st in ("OPTIMAL", "FEASIBLE"):
        remember()
        stages_done.append("FILL_FACILITY_BUDGET")
        stage_status = "OPTIMAL" if (st == "OPTIMAL" and not timed_out) else "FEASIBLE"
        if st == "FEASIBLE":
            timed_out = True
    else:
        timed_out = True
        remember()

    selected = sorted({int(j) for j in chosen if 0 <= int(j) < n_candidates})
    if not selected:
        return McplpSolution(
            status="TIMEOUT",
            objective_weight=0.0,
            solve_time_ms=(time.monotonic() - started) * 1000,
            wall_time_seconds=time.monotonic() - started,
            message="p-Center 模型在时间限制内未找到可行解",
            **status_base,
        )
    evald = _evaluate_selection(weights, baseline, cd, selected)
    elapsed = time.monotonic() - started
    status = "FEASIBLE" if timed_out or stage_status == "FEASIBLE" else "OPTIMAL"
    extra = {
        "model": "P_CENTER_CP_SAT",
        "solver": "Google OR-Tools CP-SAT",
        "algorithm": "STANDARD_P_CENTER",
        "objective": "min max_i d_i（最差最近设施路网阻抗距离；未服务需求不贡献距离并单独披露）",
        "objectiveUnit": "最差最近设施路网距离（米）",
        "stagesCompleted": stages_done,
        "weightScale": _WEIGHT_SCALE,
        "distanceScale": _DISTANCE_SCALE,
        "worstTravelMeters": evald["worstTravelMeters"],
        "meanTravelMeters": evald["meanTravelMeters"],
        "weightedTravelMeters": evald["weightedTravelMeters"],
        "servedDemandWeight": evald["servedDemandWeight"],
        "unservedDemandWeight": evald["unservedDemandWeight"],
        "unservedDemandCount": evald["unservedDemandCount"],
        "baselineWorstTravelMeters": evald["baselineWorstTravelMeters"],
        "baselineMeanTravelMeters": evald["baselineMeanTravelMeters"],
        "note": "标准 p-Center 精确模型；基线可算需求按 min(基线, 选中候选) 取最近距离，未服务需求单列不混入最差值；缺失距离不当作 0。",
    }
    constraints = {
        "facilityBudget": "sum_j y_j <= k",
        "worstDistance": "D >= min baseline/selected nearest distance",
        "assignment": "z_ij <= y_j, sum_j z_ij <= 1",
        "distanceMissingTreatment": "None=未吸附或不可达，不当作 0；未服务需求单独披露 unservedDemandWeight",
        "timeLimitSeconds": float(time_limit_seconds),
    }
    return McplpSolution(
        status=status,
        objective_weight=float(evald["worstTravelMeters"] or 0.0),
        selected_indices=selected,
        solve_time_ms=elapsed * 1000,
        wall_time_seconds=elapsed,
        gap=None,
        solver_status_raw=stage_status,
        message=("p-Center 独立模型在时间限制内求得可行解（未证明最优）" if status == "FEASIBLE" else "p-Center 独立模型已证明为当前距离矩阵下的最优解"),
        k=int(k),
        candidate_count=n_candidates,
        demand_count=n_demand,
        demand_covered_count=int(evald["servedDemandWeight"] > 0),
        constraints=constraints,
        extra=extra,
        algorithm_name=P_CENTER_ALGORITHM_NAME,
        algorithm_version=P_CENTER_VERSION,
    )


__all__ = [
    "P_CENTER_ALGORITHM_NAME",
    "P_CENTER_VERSION",
    "P_MEDIAN_ALGORITHM_NAME",
    "P_MEDIAN_VERSION",
    "solve_p_center",
    "solve_p_median",
]
