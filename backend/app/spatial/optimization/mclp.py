"""MCLP（最大覆盖选址）OR-Tools CP-SAT 求解器适配。

模型：
    max  sum_i w_i * y_i
    s.t. y_i <= sum_{j in N(i)} x_j     对每个未覆盖需求点 i
         sum_j x_j <= k
         x_j, y_i ∈ {0,1}

w_i 为尚未被既有设施覆盖的需求代理权重；目标值为新增覆盖权重。
求解状态、目标值、约束、耗时、gap 随结果记录。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

ALGORITHM_NAME = "MCLP_CP_SAT"
ALGORITHM_VERSION = "1.0.0"

SOLUTION_STATUSES = frozenset({"OPTIMAL", "FEASIBLE"})


@dataclass
class McplpSolution:
    status: str
    objective_weight: float
    selected_indices: list[int] = field(default_factory=list)
    solve_time_ms: float = 0.0
    wall_time_seconds: float = 0.0
    gap: float | None = None
    solver_status_raw: str = ""
    message: str = ""
    k: int = 0
    candidate_count: int = 0
    demand_count: int = 0
    demand_covered_count: int = 0
    model_scale: int = 1_000_000
    constraints: dict = field(default_factory=dict)
    algorithm_name: str = ALGORITHM_NAME
    algorithm_version: str = ALGORITHM_VERSION
    extra: dict = field(default_factory=dict)

    @property
    def has_solution(self) -> bool:
        return self.status in SOLUTION_STATUSES

    def summary(self) -> dict:
        return {
            "algorithmName": self.algorithm_name,
            "algorithmVersion": self.algorithm_version,
            "solver": "Google OR-Tools CP-SAT",
            "status": self.status,
            "hasSolution": self.has_solution,
            "objectiveValue": round(self.objective_weight, 6),
            "objectiveUnit": "新增覆盖的代理需求权重",
            "selectedIndices": list(self.selected_indices),
            "selectedCount": len(self.selected_indices),
            "k": self.k,
            "solveTimeMs": round(self.solve_time_ms, 3),
            "wallTimeSeconds": round(self.wall_time_seconds, 3),
            "gap": round(self.gap, 6) if self.gap is not None else None,
            "solverStatusRaw": self.solver_status_raw,
            "message": self.message,
            "candidateCount": self.candidate_count,
            "demandCount": self.demand_count,
            "demandCoveredCount": self.demand_covered_count,
            "modelScale": self.model_scale,
            "constraints": self.constraints,
            **self.extra,
        }


def solve_mclp(
    weights: list[float],
    covering: list[list[int]],
    k: int,
    *,
    time_limit_seconds: float = 5.0,
    candidate_count: int | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> McplpSolution:
    """weights[i] 为需求点 i 的权重；covering[i] 为覆盖需求点 i 的候选索引列表。"""
    from ortools.sat.python import cp_model

    candidate_count = candidate_count if candidate_count is not None else (max((max(c) for c in covering if c), default=-1) + 1)
    demand_count = len(weights)
    status_base = {"candidate_count": candidate_count, "demand_count": demand_count, "k": k}
    if k <= 0:
        return McplpSolution(status="INVALID_INPUT", objective_weight=0.0, message="设施数量 k 必须大于 0", **status_base)
    if demand_count == 0:
        return McplpSolution(status="NO_DEMAND", objective_weight=0.0, message="没有需求代理点", **status_base)

    scale = 1_000_000
    int_weights = [max(0, int(round(w * scale))) for w in weights]
    positive_demand = [i for i, w in enumerate(int_weights) if w > 0]
    # 先判断是否存在未满足需求，再判断候选点：覆盖率已达100%时即使候选点为0，
    # 正确状态是“无未满足需求”而不是“没有可行候选点”。
    if not positive_demand:
        return McplpSolution(
            status="NO_UNMET_DEMAND",
            objective_weight=0.0,
            message="没有尚未被既有设施覆盖的正权重需求代理点（新增设施无边际覆盖增益）",
            **status_base,
        )
    if candidate_count <= 0:
        return McplpSolution(status="NO_CANDIDATES", objective_weight=0.0, message="没有满足硬约束的候选点", **status_base)
    if not any(
        any(0 <= j < candidate_count for j in (covering[i] if i < len(covering) else []))
        for i in positive_demand
    ):
        return McplpSolution(
            status="NO_COVERAGE_GAIN",
            objective_weight=0.0,
            message="存在未满足需求，但候选点对任何正权重需求都没有覆盖链接，无法产生新增覆盖增益；未选择候选点",
            **status_base,
        )

    model = cp_model.CpModel()
    x = [model.NewBoolVar(f"x_{j}") for j in range(candidate_count)]
    y: dict[int, cp_model.IntVar] = {}
    total_links = 0
    for i in positive_demand:
        cover = [j for j in covering[i] if 0 <= j < candidate_count]
        if not cover:
            # 无候选覆盖：y_i 必为 0，不建变量（计入未覆盖）
            continue
        yi = model.NewBoolVar(f"y_{i}")
        y[i] = yi
        total_links += len(cover)
        model.Add(yi <= sum(x[j] for j in cover))
    model.Add(sum(x) <= k)
    if y:
        model.Maximize(sum(int_weights[i] * y[i] for i in y))
    else:
        model.Maximize(0)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.01, float(time_limit_seconds))
    solver.parameters.num_search_workers = 1
    # 固定随机种子，保证同输入可复现
    solver.parameters.random_seed = 0

    started = time.perf_counter()
    try:
        raw_status = solver.Solve(model)
    except Exception as exc:  # noqa: BLE001
        elapsed = (time.perf_counter() - started) * 1000.0
        return McplpSolution(
            status="MODEL_INVALID",
            objective_weight=0.0,
            solve_time_ms=elapsed,
            wall_time_seconds=elapsed / 1000.0,
            message=f"求解器异常：{exc}",
            **status_base,
        )
    elapsed = (time.perf_counter() - started) * 1000.0
    if cancel_check is not None:
        cancel_check()

    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "TIMEOUT",
    }
    raw_name = solver.StatusName(raw_status)
    status = status_map.get(raw_status, raw_name)
    constraints = {
        "facilityBudget": {"type": "sum(x_j) <= k", "k": k},
        "coverageLink": "y_i <= sum(x_j for j covering i)",
        "variableDomain": "x_j, y_i in {0,1}",
        "objective": "maximize sum_i w_i * y_i",
        "linkCount": total_links,
        "timeLimitSeconds": float(time_limit_seconds),
        "numSearchWorkers": 1,
    }
    if status in SOLUTION_STATUSES:
        selected = [j for j in range(candidate_count) if solver.Value(x[j]) == 1]
        obj_int = int(round(solver.ObjectiveValue()))
        covered_count = sum(1 for v in y.values() if solver.Value(v) == 1)
        bound = float(solver.BestObjectiveBound())
        gap = None
        if status == "FEASIBLE" and obj_int > 0:
            gap = max(0.0, (solver.ObjectiveValue() - bound) / solver.ObjectiveValue())
        messages = {
            "OPTIMAL": "已证明为当前模型与数据下的最优解",
            "FEASIBLE": "在时间限制内找到可行解，但未证明最优",
        }
        return McplpSolution(
            status=status,
            objective_weight=obj_int / scale,
            selected_indices=selected,
            solve_time_ms=elapsed,
            wall_time_seconds=elapsed / 1000.0,
            gap=gap,
            solver_status_raw=raw_name,
            message=messages[status],
            demand_covered_count=covered_count,
            model_scale=scale,
            constraints=constraints,
            **status_base,
        )

    messages = {
        "INFEASIBLE": "模型无可行解",
        "TIMEOUT": "求解超时，未获得可行解",
        "MODEL_INVALID": "模型无效，无法求解",
    }
    return McplpSolution(
        status=status,
        objective_weight=0.0,
        solve_time_ms=elapsed,
        wall_time_seconds=elapsed / 1000.0,
        solver_status_raw=raw_name,
        message=messages.get(status, f"求解结束状态：{raw_name}"),
        model_scale=scale,
        constraints=constraints,
        **status_base,
    )
