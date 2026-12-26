"""选址优化节点（欧氏 MCLP 与路网多目标）（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from app.agent.graph.helpers import (
    _dataset_points,
    _merge_warnings,
    _to_metric_points,
)
from app.agent.graph.state import AnalysisState
from app.core.exceptions import AppError
from app.domain.events import utc_now_iso
from app.domain.facility_count import reconcile_suggested_facility_count
from app.spatial.accessibility.walking import (
    DEFAULT_MAX_SNAP_METERS,
    evaluate_walking_selection,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_NAME as MCLP_NAME,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_VERSION as MCLP_VERSION,
)
from app.spatial.optimization.mclp import (
    McplpSolution,
)
from app.spatial.optimization.p_median_p_center import (
    P_CENTER_ALGORITHM_NAME,
    P_MEDIAN_ALGORITHM_NAME,
    solve_p_center,
    solve_p_median,
)
from app.spatial.optimization.road_multiobjective import (
    ROAD_MULTI_OBJECTIVE_NAME,
    ROAD_MULTI_OBJECTIVE_VERSION,
    solve_road_multiobjective,
)

logger = logging.getLogger(__name__)


def _run_standalone_walking_solvers(matrix: dict[str, Any], k: int, time_limit_seconds: float) -> dict[str, Any]:
    """在同一路网阻抗矩阵上独立运行标准 p-Median 与 p-Center（对照披露，不替代主解）。"""
    weights = [float(v) for v in (matrix.get("weights") or [])]
    baseline = matrix.get("baselineDistancesMeters") or []
    candidate_distances = matrix.get("candidateDistancesMeters") or []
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
            summary["algorithmName"] = algorithm
            section[key] = summary
        except Exception as exc:  # noqa: BLE001 - 对照模型失败不阻断主流程，显式披露
            logger.warning("独立 %s 求解失败：%s: %s", algorithm, type(exc).__name__, exc)
            section[key] = {"status": "ERROR", "algorithmName": algorithm, "message": f"{type(exc).__name__}: {exc}"}
    return section

class OptimizationNodesMixin:
    def run_optimization(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "OPTIMIZING")
        ws = self._ws(task_id)
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        settings = self.settings
        k = int(state["parameters"]["newFacilityCount"]["effectiveValue"])
        if k == 0:
            # 仅分析现状：不运行 MCLP / What-if，保持同一 taskId 正常完成
            ws.optimization = None
            ws.scenarios = []
            ws.selection_method = "NONE_COVERAGE_ONLY"
            message = "newFacilityCount=0：仅分析现状覆盖，不启用候选点生成、单点评分与 MCLP 组合优化"
            summary = {
                "status": "SKIPPED_COVERAGE_ONLY",
                "hasSolution": False,
                "selectionMethod": "NONE_COVERAGE_ONLY",
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "objectiveValue": 0.0,
                "gap": None,
                "solveTimeMs": 0.0,
                "whatIfCount": 0,
                "coverageOnly": True,
                "message": message,
            }
            self.publisher.publish(
                task_id,
                "optimization_completed",
                {
                    "optimization": summary,
                    "selectionMethod": "NONE_COVERAGE_ONLY",
                    "selectedCandidateIds": [],
                    "selectedCount": 0,
                    "whatIfScenarios": [],
                    "skipped": True,
                    "message": message,
                },
            )
            return {"optimization_summary": summary, "warnings": list(state.get("warnings", []))}
        coverage = ws.coverage
        demand_grid = ws.demand_grid
        candidate_result = ws.candidate_result
        if coverage is None or demand_grid is None or candidate_result is None:
            raise AppError("OPTIMIZATION_FAILED", "组合优化缺少覆盖/需求/候选结果", status_code=422)
        threshold = float(state["parameters"]["serviceThresholdMeters"]["effectiveValue"])
        epsg = coverage.metric_epsg
        facilities = _dataset_points(ws.datasets["pharmacies"])
        cands = list(candidate_result.candidates)
        by_index = {c.index: c for c in cands}
        cands_by_index = sorted(cands, key=lambda c: c.index)
        points = demand_grid.points
        demand_xy = np.array([(p.x, p.y) for p in points], dtype=float) if points else np.empty((0, 2), dtype=float)
        demand_w = np.array([p.weight for p in points], dtype=float) if points else np.empty(0, dtype=float)
        existing_xy = _to_metric_points(facilities, epsg)
        baseline_mask = np.zeros(len(points), dtype=bool)
        if len(existing_xy) and len(demand_xy):
            radius_sq = threshold * threshold
            for start in range(0, len(demand_xy), 500):
                chunk = demand_xy[start : start + 500]
                diff = chunk[:, None, :] - existing_xy[None, :, :]
                dist_sq = np.sum(diff * diff, axis=2)
                baseline_mask[start : start + 500] = np.any(dist_sq <= radius_sq, axis=1)
        weights_arr = np.where(baseline_mask, 0.0, demand_w) if len(demand_w) else np.empty(0)
        weights = [float(v) for v in weights_arr]

        covering: list[list[int]] = []
        if cands_by_index and len(demand_xy):
            cand_xy = np.array([(c.x, c.y) for c in cands_by_index], dtype=float)
            radius_sq = threshold * threshold
            for start in range(0, len(demand_xy), 500):
                chunk = demand_xy[start : start + 500]
                diff = chunk[:, None, :] - cand_xy[None, :, :]
                dist_sq = np.sum(diff * diff, axis=2)
                mask = dist_sq <= radius_sq
                for row in mask:
                    covering.append(np.flatnonzero(row).astype(int).tolist())
        else:
            covering = [[] for _ in range(len(points))]

        time_limit = float(settings.mclp_time_limit_seconds)

        def solve_for(k_value: int):
            # 阶段 14：MCLP 求解改由白名单 Skill `optimization.solve_mclp`（Registry）执行；
            # toolbox 仍调用同一 OR-Tools solve_mclp；由 summary 重建 McplpSolution 供后续选中/What-if 使用。
            skill_result = self.skills.execute(
                "optimization.solve_mclp",
                {
                    "weights": weights,
                    "covering": covering,
                    "k": k_value,
                    "timeLimitSeconds": time_limit,
                    "candidateCount": len(cands_by_index),
                },
                services=self.application,
                preconditions={},
            )
            self._audit_skill(task_id, "run_optimization", skill_result)
            if not skill_result.success or not isinstance(skill_result.output, dict):
                error = skill_result.error or {}
                raise AppError(
                    "OPTIMIZATION_FAILED",
                    f"MCLP 求解工具执行失败：{error.get('message', '未知错误')}",
                    {"skill": "optimization.solve_mclp", "error": error},
                    status_code=422,
                )
            summary = skill_result.output["solution"]
            return McplpSolution(
                status=str(summary["status"]),
                objective_weight=float(summary["objectiveValue"]),
                selected_indices=[int(v) for v in summary.get("selectedIndices", [])],
                solve_time_ms=float(summary.get("solveTimeMs", 0.0)),
                wall_time_seconds=float(summary.get("wallTimeSeconds", 0.0)),
                gap=(float(summary["gap"]) if summary.get("gap") is not None else None),
                solver_status_raw=str(summary.get("solverStatusRaw", "")),
                message=str(summary.get("message", "")),
                k=int(summary.get("k", k_value)),
                candidate_count=int(summary.get("candidateCount", len(cands_by_index))),
                demand_count=int(summary.get("demandCount", len(points))),
                demand_covered_count=int(summary.get("demandCoveredCount", 0)),
                model_scale=int(summary.get("modelScale", 1_000_000)),
                constraints=dict(summary.get("constraints") or {}),
            )

        candidate_xy = np.asarray([(c.x, c.y) for c in cands_by_index], dtype=float) if cands_by_index else np.empty((0, 2), dtype=float)
        effective_mode = str(state.get("effective_data_mode") or "REAL")
        walking_access, walking_matrix = self._compute_ws_walking_accessibility(
            ws,
            threshold=threshold,
            epsg=epsg,
            existing_xy=existing_xy,
            candidate_xy=candidate_xy,
            data_mode=effective_mode,
            max_snap_meters=float(strategy.internal.get("walkingMaxSnapMeters", DEFAULT_MAX_SNAP_METERS)),
        )
        ws.walking_access = walking_access
        ws.walking_matrix = walking_matrix
        walking_primary = bool(effective_mode == "REAL" and walking_access.get("available") and walking_matrix and walking_matrix.get("available"))
        count_item = state["parameters"].get("newFacilityCount") or {}
        requested_count = int(count_item.get("effectiveValue", k) or 0)
        count_source = str(count_item.get("source") or "UNKNOWN")
        auto_full_coverage_suppress = False
        if walking_primary and walking_matrix is not None and count_source == "AUTO_ESTIMATED":
            baseline_walk_eval = evaluate_walking_selection(walking_matrix, [])
            auto_full_coverage_suppress = bool(
                float(coverage.area_coverage_ratio or 0.0) >= 0.999999
                and float(candidate_result.baselineCoverageRatio or 0.0) >= 0.999999
                and float(baseline_walk_eval.get("baselineCoverageRatio") or 0.0) >= 0.999999
            )

        def solve_primary(k_value: int) -> McplpSolution:
            if not walking_primary:
                return solve_for(k_value)
            assert walking_matrix is not None
            return solve_road_multiobjective(
                demand_weights=[float(v) for v in walking_matrix["weights"]],
                baseline_distances=walking_matrix["baselineDistancesMeters"],
                candidate_distances=walking_matrix["candidateDistancesMeters"],
                candidate_candidate_distances=walking_matrix["candidateCandidateDistancesMeters"],
                threshold_meters=threshold,
                k=int(k_value),
                time_limit_seconds=float(time_limit),
                allow_travel_only=not auto_full_coverage_suppress,
            )

        solution = solve_primary(k)
        self._checkpoint(task_id)
        ws.optimization = solution
        if walking_primary:
            walking_access["primaryModel"] = ROAD_MULTI_OBJECTIVE_NAME
            walking_access["analysisMode"] = "WALKING_NETWORK"
        else:
            walking_access["primaryModel"] = "EUCLIDEAN_FALLBACK_MCLP_CP_SAT"
            walking_access["analysisMode"] = "EUCLIDEAN_FALLBACK"
            walking_access["fallbackReason"] = (
                "MOCK_SYNTHETIC_NETWORK_NOT_USED_FOR_REAL_WALKING"
                if effective_mode != "REAL"
                else (walking_access.get("status") or "NO_WALKING_NETWORK")
            )
            walking_access["warnings"] = list(walking_access.get("warnings") or []) + [
                "主优化显式降级为欧氏距离 MCLP；未使用步行网络口径，不提供步行时间，不能把该结果描述为真实步行可达性优化。"
            ]
        self._checkpoint(task_id)

        for cand in cands:
            cand.selectedByOptimization = False
            cand.optimizationGroupRank = None
        selected_ids: list[str] = []
        if solution.has_solution:
            for rank, idx in enumerate(solution.selected_indices, start=1):
                cand = by_index.get(idx)
                if cand is not None:
                    cand.selectedByOptimization = True
                    cand.optimizationGroupRank = rank
                    selected_ids.append(cand.candidateId)
            selection_method = ROAD_MULTI_OBJECTIVE_NAME if walking_primary else "MCLP_CP_SAT"
        elif solution.status == "NO_UNMET_DEMAND":
            selection_method = "NONE_NO_UNMET_DEMAND"
        elif not cands:
            selection_method = "NONE_NO_CANDIDATES"
        else:
            selection_method = "SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED"

        # 阶段 22：旧版辅助网络诊断保留用于向后兼容；主模型已经独立使用 walkingAccessibility。
        # 对路网主模式，额外记录选中解的道路评价；不对路网主解重复求欧氏网络辅助推荐。
        if walking_primary and walking_matrix is not None:
            walking_access["selectedEvaluation"] = evaluate_walking_selection(walking_matrix, [int(i) for i in solution.selected_indices] if solution.has_solution else [])
            walking_access["selectedCandidateIds"] = list(selected_ids)
            for entry in walking_access["selectedEvaluation"].get("perCandidate", []) or []:
                idx = int(entry.get("candidateIndex", -1))
                if idx in by_index:
                    entry["candidateId"] = by_index[idx].candidateId
            if auto_full_coverage_suppress:
                walking_access["standaloneSolvers"] = {"suppressedBy": "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"}
            else:
                standalone = _run_standalone_walking_solvers(
                    walking_matrix,
                    k,
                    float(getattr(settings, "standalone_solver_time_limit_seconds", 2.0)),
                )
                primary_selection = sorted(int(i) for i in solution.selected_indices) if solution.has_solution else []
                for key in ("pMedian", "pCenter"):
                    item = standalone.get(key)
                    if not isinstance(item, dict) or not isinstance(item.get("selectedIndices"), list):
                        continue
                    indices = [int(j) for j in item["selectedIndices"] if isinstance(j, (int, float))]
                    item["selectedCandidateIds"] = [cands_by_index[j].candidateId for j in indices if 0 <= j < len(cands_by_index)]
                    item["sameAsPrimarySelection"] = sorted(indices) == primary_selection
                walking_access["standaloneSolvers"] = standalone
            ws.walking_access = walking_access
        self._compute_network_access(
            task_id,
            ws,
            threshold=threshold,
            epsg=epsg,
            existing_xy=existing_xy,
            candidate_xy=candidate_xy,
            selected_indices=[int(i) for i in solution.selected_indices] if solution.has_solution else [],
            data_mode=str(state.get("effective_data_mode") or "REAL"),
        )
        if not walking_primary:
            self._solve_network_mclp(
                task_id,
                ws,
                threshold=threshold,
                epsg=epsg,
                existing_xy=existing_xy,
                candidate_result=candidate_result,
                primary_solution=solution,
                k=k,
                time_limit=time_limit,
                data_mode=effective_mode,
            )
        else:
            network_access = ws.network_access or {}
            if network_access:
                network_access["legacyAuxiliaryOnly"] = True
                network_access["note"] = (
                    "旧版道路几何节点网络辅助诊断；不是本任务主选址模型。"
                    "主模型请查看 metrics.walkingAccessibility（边吸附步行图、多目标 CP-SAT）。"
                )
                ws.network_access = network_access

        # What-if：同一数据快照、候选集、需求代理权重与算法版本下比较不同设施数量
        scenarios: list[dict[str, Any]] = []
        if cands_by_index:
            requested_counts = {int(c) for c in (strategy.internal.get("whatIfCounts") or []) if int(c) > 0}
            requested_counts.add(k)
            for count in sorted(requested_counts):
                sol = solution if count == k else solve_primary(count)
                self._checkpoint(task_id)
                if sol.has_solution:
                    scenario_ids = [by_index[j].candidateId for j in sol.selected_indices if j in by_index]
                    if walking_primary and walking_matrix is not None:
                        ev = evaluate_walking_selection(walking_matrix, [int(i) for i in sol.selected_indices])
                        scenarios.append(
                            {
                                "facilityCount": count,
                                "selectedCount": len(scenario_ids),
                                "selectedCandidateIds": scenario_ids,
                                "status": sol.status,
                                "hasSolution": True,
                                "analysisMode": "WALKING_NETWORK",
                                "objectiveValue": round(float(sol.objective_weight), 6),
                                "newlyCoveredWeight": round(float(ev["addedCoveredWeight"]), 6),
                                "baselineCoveredWeight": ev["baselineCoveredWeight"],
                                "totalDemandWeight": round(float(sum(walking_matrix["weights"])), 6),
                                "coverageRatioBefore": ev["baselineCoverageRatio"],
                                "coverageRatioAfter": ev["afterCoverageRatio"],
                                "improvement": ev["coverageImprovement"],
                                "meanTravelBeforeMeters": ev["baselineMeanTravelMeters"],
                                "meanTravelAfterMeters": ev["afterMeanTravelMeters"],
                                "meanTravelImprovementMeters": ev["meanTravelImprovementMeters"],
                                "worstTravelBeforeMeters": ev["baselineWorstTravelMeters"],
                                "worstTravelAfterMeters": ev["afterWorstTravelMeters"],
                                "worstTravelImprovementMeters": ev["worstTravelImprovementMeters"],
                                "overlapWithExistingRatio": ev["overlapWithExistingRatio"],
                                "solveTimeMs": round(sol.solve_time_ms, 3),
                                "gap": round(sol.gap, 6) if sol.gap is not None else None,
                                "solver": "OR-Tools CP-SAT",
                                "assumption": "同一真实步行路网快照、需求代理权重、候选集、服务半径与既有覆盖基线；覆盖为路网最短路口径，不是真实人口或未来收益",
                            }
                        )
                    else:
                        new_weight = float(sol.objective_weight)
                        after_ratio = (candidate_result.baselineCoveredWeight + new_weight) / candidate_result.totalDemandWeight if candidate_result.totalDemandWeight > 0 else 0.0
                        scenarios.append(
                            {
                                "facilityCount": count,
                                "selectedCount": len(scenario_ids),
                                "selectedCandidateIds": scenario_ids,
                                "status": sol.status,
                                "hasSolution": True,
                                "analysisMode": "EUCLIDEAN_FALLBACK",
                                "objectiveValue": round(new_weight, 6),
                                "newlyCoveredWeight": round(new_weight, 6),
                                "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
                                "totalDemandWeight": candidate_result.totalDemandWeight,
                                "coverageRatioBefore": round(candidate_result.baselineCoverageRatio, 6),
                                "coverageRatioAfter": round(min(1.0, after_ratio), 6),
                                "improvement": round(after_ratio - candidate_result.baselineCoverageRatio, 6),
                                "solveTimeMs": round(sol.solve_time_ms, 3),
                                "gap": round(sol.gap, 6) if sol.gap is not None else None,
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
                            "status": sol.status,
                            "hasSolution": False,
                            "analysisMode": "WALKING_NETWORK" if walking_primary else "EUCLIDEAN_FALLBACK",
                            "objectiveValue": 0.0,
                            "newlyCoveredWeight": 0.0,
                            "baselineCoveredWeight": walking_access.get("baselineCoveredWeight", 0.0) if walking_primary else candidate_result.baselineCoveredWeight,
                            "totalDemandWeight": walking_access.get("totalDemandWeight", 0.0) if walking_primary else candidate_result.totalDemandWeight,
                            "coverageRatioBefore": baseline_ratio,
                            "coverageRatioAfter": None,
                            "improvement": None,
                            "solveTimeMs": round(sol.solve_time_ms, 3),
                            "gap": round(sol.gap, 6) if sol.gap is not None else None,
                            "solver": "OR-Tools CP-SAT",
                            "assumption": "同一数据快照、需求代理/路网口径、候选集、服务半径与既有覆盖基线；未获得可行解，不能给出覆盖变化结论",
                        }
                    )
        ws.scenarios = scenarios
        ws.selection_method = selection_method

        demand_payload = {
            "basis": demand_grid.basis,
            "basisLabel": demand_grid.basis_label,
            "isProxy": True,
            "notPopulation": True,
            "demandPointCount": len(points),
            "spacingMeters": round(demand_grid.spacing_meters, 2),
            "anchorCount": demand_grid.anchor_count,
            "totalDemandWeight": candidate_result.totalDemandWeight,
            "totalUncoveredWeight": candidate_result.totalUncoveredWeight,
            "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
            "baselineCoveredPoints": candidate_result.baselineCoveredPoints,
            "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
            "warnings": list(demand_grid.warnings),
        }
        scoring_payload = {
            "version": candidate_result.scoringVersion,
            "weightsOriginal": candidate_result.weights_original,
            "weightsApplied": candidate_result.weights_applied,
            "unavailableDimensions": candidate_result.unavailable_dimensions,
            "note": "单点评分：加权和仅评价候选点自身；某维度数据缺失时标记不可用并仅对有效维度重新归一化",
        }
        if auto_full_coverage_suppress:
            suggested_count = 0
            suggested_basis = "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"
            suggested_rationale = (
                "现状面积覆盖率、需求代理覆盖率与真实步行路网基线覆盖率均已达到 100%；"
                "没有新增覆盖的代理需求。自动评估预算不将出行距离的小幅改善作为推荐新增的理由，"
                "业务建议新增数量调整为 0 家，不推荐候选点。"
            )
        elif count_source == "AUTO_ESTIMATED" and walking_primary and walking_matrix is not None:
            suggested_eval = evaluate_walking_selection(
                walking_matrix,
                [int(i) for i in solution.selected_indices] if solution.has_solution else [],
            )
            mean_improvement = float(suggested_eval.get("meanTravelImprovementMeters") or 0.0)
            worst_improvement = float(suggested_eval.get("worstTravelImprovementMeters") or 0.0)
            coverage_improvement = float(suggested_eval.get("coverageImprovement") or 0.0)
            has_marginal_benefit = bool(
                solution.has_solution
                and selected_ids
                and (coverage_improvement > 1e-9 or mean_improvement > 0.01 or worst_improvement > 0.01)
            )
            if has_marginal_benefit:
                suggested_count = len(selected_ids)
                suggested_basis = "WALKING_NETWORK_MARGINAL_BENEFIT"
                suggested_rationale = (
                    "按真实步行路网与多目标结果校正：现状路网覆盖率 "
                    f"{suggested_eval.get('baselineCoverageRatio', 0.0):.4f} → {suggested_eval.get('afterCoverageRatio', 0.0):.4f}，"
                    f"加权平均出行距离改善 {mean_improvement:.1f} m，最差出行距离改善 {worst_improvement:.1f} m；"
                    f"模型实际选出 {len(selected_ids)} 个互不冗余（分层目标下）的推荐点，因此业务建议为 {len(selected_ids)} 家。"
                    "该建议不来自面积配额，而是路网优化结果；若请求预算大于实际选出数，目标函数认为额外设施不增加覆盖或出行收益。"
                )
            else:
                suggested_count = 0
                suggested_basis = "AUTO_ESTIMATED_SUPPRESSED_NO_WALKING_BENEFIT"
                suggested_rationale = (
                    "按真实步行路网与多目标结果校正：现状路网覆盖率 "
                    f"{suggested_eval.get('baselineCoverageRatio', 0.0):.4f}，平均/最差出行距离未显示可改善的候选收益或没有可行解；"
                    "当前没有足够的新增需求，暂不建议新增；没有伪造候选点或推荐坐标。"
                )
        else:
            suggested_count, suggested_basis, suggested_rationale = reconcile_suggested_facility_count(
                requested_count=requested_count,
                count_source=count_source,
                area_coverage_ratio=float(coverage.area_coverage_ratio or 0.0),
                demand_coverage_ratio=float(candidate_result.baselineCoverageRatio or 0.0),
            )
        # Reconcile the business recommendation with the actual optimizer outcome. The
        # user's requested budget stays in parameters/requestedFacilityCount; when MCLP
        # yields no selected point, “business suggested count” must be 0, not the budget.
        if (
            solution is not None
            and not solution.has_solution
            and not selected_ids
            and solution.status in ("NO_UNMET_DEMAND", "NO_COVERAGE_GAIN", "NO_CANDIDATES")
            and suggested_basis != "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"
        ):
            suggested_count = 0
            suggested_basis = "RECONCILED_NO_SELECTED_FACILITY"
            suggested_rationale = (
                f"请求新增预算为 {requested_count} 家；MCLP/组合优化状态 {solution.status}，"
                "候选池中实际选中 0 个（selectionShortfall="
                f"{max(0, requested_count - len(selected_ids))}）。业务建议新增数量校正为 0 家；"
                "请求预算仅保留为分析预算，不代表已验证的新增需求或推荐点。"
            )
        candidate_audit = dict(candidate_result.audit or {})
        audit_counts = dict(candidate_audit.get("counts") or {})
        audit_counts["mclpInputCandidateCount"] = len(cands_by_index)
        audit_counts["mclpSelectedCount"] = len(selected_ids)
        candidate_audit.update(audit_counts)
        candidate_audit["counts"] = audit_counts
        audit_stages = [
            stage for stage in (candidate_audit.get("stages") or [])
            if stage.get("stage") not in ("MCLP_INPUT", "MCLP_SELECTION")
        ]
        audit_stages.extend(
            [
                {"stage": "MCLP_INPUT", "executed": True, "count": len(cands_by_index), "reason": None},
                {"stage": "MCLP_SELECTION", "executed": True, "count": len(selected_ids), "reason": solution.status},
            ]
        )
        candidate_audit["stages"] = audit_stages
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
        candidate_payload = {
            "taskId": task_id,
            "coordinateSystem": "WGS84",
            "coordinateSemantic": "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）",
            "items": candidate_items,
            "candidateCount": len(cands),
            "suggestedFacilityCount": suggested_count,
            "suggestedFacilityCountSource": suggested_basis,
            "suggestedFacilityCountRationale": suggested_rationale,
            "selectedFacilityCount": len(selected_ids),
            "candidateAudit": candidate_audit,
            "selectionMethod": selection_method,
            "analysisMode": "WALKING_NETWORK" if walking_primary else "EUCLIDEAN_FALLBACK",
            "optimizationModel": ROAD_MULTI_OBJECTIVE_NAME if walking_primary else "MCLP_CP_SAT",
            "walkingAccessibility": walking_access,
            "candidateShortfall": max(0, k - len(cands_by_index)),
            "selectionShortfall": max(0, k - len(selected_ids)),
            "algorithmName": ROAD_MULTI_OBJECTIVE_NAME if walking_primary else MCLP_NAME,
            "algorithmVersion": ROAD_MULTI_OBJECTIVE_VERSION if walking_primary else MCLP_VERSION,
            "optimizationStatus": solution.status,
            "optimizationSummary": solution.summary(),
            "optimizationMessage": solution.message,
            "selectedCandidateIds": selected_ids,
            "selectedCount": len(selected_ids),
            "requestedFacilityCount": k,
            "whatIf": scenarios,
            "scoring": scoring_payload,
            "demandGrid": demand_payload,
            "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
            "coverageAreaCoverageRatio": float(coverage.area_coverage_ratio or 0.0),
            "demandBaselineCoverageRatio": float(candidate_result.baselineCoverageRatio or 0.0),
            "limitations": list(strategy.disclaimers),
            "generatedAt": utc_now_iso(),
        }
        ws.candidate_payload = candidate_payload

        warnings = list(state.get("warnings", []))
        model_label = "路网多目标模型" if walking_primary else "MCLP"
        if solution.status == "FEASIBLE":
            warnings.append(f"{model_label}在 {time_limit:g} 秒时间限制内仅找到可行解，未证明最优")
        elif solution.status == "NO_UNMET_DEMAND":
            if walking_primary:
                warnings.append("路网多目标状态 NO_UNMET_DEMAND：现状需求点的路网覆盖已达到服务阈值，且候选点不能改善其出行距离；没有新增需求，未产生推荐点。")
            else:
                warnings.append(
                    f"MCLP 状态 NO_UNMET_DEMAND：现状面积与需求代理覆盖已充分，没有尚未被既有{strategy.facilityLabel}覆盖的正权重需求，新增覆盖增益为0（欧氏降级模式）；未产生推荐候选点。"
                )
            if suggested_count == 0 and count_source == "AUTO_ESTIMATED":
                warnings.append(f"自动建议新增数量已按实际覆盖结果调整为0：{suggested_rationale}")
        elif not solution.has_solution:
            warnings.append(f"{model_label}未获得可行解（状态 {solution.status}）：候选点列表仅代表单点评分排序，不代表组合最优，不可直接作为推荐方案")
        if len(cands_by_index) < k and cands_by_index:
            warnings.append(f"满足硬约束的候选点仅 {len(cands_by_index)} 个，少于请求新增设施数量 {k}")
        if solution.has_solution and len(selected_ids) < k:
            warnings.append(
                f"{model_label}实际只选择 {len(selected_ids)} 个候选点，少于请求预算 {k}：没有伪造额外推荐坐标；"
                "可能原因是可用候选不足，或分层目标下额外候选不增加覆盖/出行收益。"
            )
        warnings = _merge_warnings(warnings)
        summary = {
            "status": solution.status,
            "hasSolution": solution.has_solution,
            "selectionMethod": selection_method,
            "selectedCandidateIds": selected_ids,
            "selectedCount": len(selected_ids),
            "objectiveValue": round(solution.objective_weight, 6),
            "gap": round(solution.gap, 6) if solution.gap is not None else None,
            "solveTimeMs": round(solution.solve_time_ms, 3),
            "whatIfCount": len(scenarios),
        }
        self.publisher.publish(
            task_id,
            "optimization_completed",
            {
                "optimization": solution.summary(),
                "selectionMethod": selection_method,
                "selectedCandidateIds": selected_ids,
                "selectedCount": len(selected_ids),
                "whatIfScenarios": scenarios,
                "message": solution.message,
            },
        )
        return {"optimization_summary": summary, "warnings": warnings}
