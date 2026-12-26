"""选址优化节点（欧氏 MCLP 与路网多目标）（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

from typing import Any

import numpy as np

from app.agent.graph.helpers import (
    _dataset_points,
    _merge_warnings,
    _to_metric_points,
)
from app.agent.graph.optimization_euclidean import build_euclidean_coverage_terms
from app.agent.graph.optimization_payloads import (
    build_candidate_audit,
    build_candidate_payload,
    build_demand_payload,
    build_optimization_summary,
    build_optimization_warnings,
    build_scoring_payload,
)
from app.agent.graph.optimization_scenarios import build_optimization_scenarios
from app.agent.graph.optimization_selection import (
    apply_primary_selection,
    attach_walking_selection,
    run_standalone_walking_solvers,
)
from app.agent.graph.state import AnalysisState
from app.core.exceptions import AppError
from app.domain.events import utc_now_iso
from app.domain.facility_count import (
    SUPPRESSED_FULL_COVERAGE_BASIS,
    suppress_auto_facility_for_full_coverage,
)
from app.domain.optimization_recommendation import reconcile_optimization_recommendation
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
from app.spatial.optimization.road_multiobjective import (
    ROAD_MULTI_OBJECTIVE_NAME,
    ROAD_MULTI_OBJECTIVE_VERSION,
    solve_road_multiobjective,
)
from app.spatial.optimization.solver_validation import (
    SolverResultValidationError,
    validate_solver_solution,
)


def _run_standalone_walking_solvers(matrix: dict[str, Any], k: int, time_limit_seconds: float) -> dict[str, Any]:
    """Backward-compatible alias for tests/importers of the extracted selection module."""
    return run_standalone_walking_solvers(matrix, k, time_limit_seconds)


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
        candidate_xy_for_matrix = np.array([(c.x, c.y) for c in cands_by_index], dtype=float) if cands_by_index else np.empty((0, 2), dtype=float)
        baseline_mask, covering = build_euclidean_coverage_terms(
            demand_xy=demand_xy,
            existing_xy=existing_xy,
            candidate_xy=candidate_xy_for_matrix,
            threshold=threshold,
        )
        weights_arr = np.where(baseline_mask, 0.0, demand_w) if len(demand_w) else np.empty(0)
        weights = [float(v) for v in weights_arr]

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

        candidate_xy = candidate_xy_for_matrix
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
        walking_eligible_candidates: list[bool] | None = None
        if walking_primary and walking_matrix is not None:
            raw_eligible = walking_matrix.get("eligibleCandidates")
            if not isinstance(raw_eligible, list) and isinstance(walking_matrix.get("cSnaps"), list):
                raw_eligible = [bool(getattr(snap, "valid", False)) for snap in walking_matrix["cSnaps"]]
            if not isinstance(raw_eligible, list) or len(raw_eligible) != len(cands_by_index):
                raise AppError(
                    "OPTIMIZATION_FAILED",
                    "步行路网候选可用性掩码缺失或与候选池数量不一致",
                    {"candidateCount": len(cands_by_index), "eligible": raw_eligible},
                    status_code=422,
                )
            walking_eligible_candidates = [bool(item) for item in raw_eligible]
            baseline_walk_eval = evaluate_walking_selection(walking_matrix, [])
            auto_full_coverage_suppress = suppress_auto_facility_for_full_coverage(
                count_source=count_source,
                area_coverage_ratio=coverage.area_coverage_ratio,
                demand_coverage_ratio=candidate_result.baselineCoverageRatio,
                walking_coverage_ratio=baseline_walk_eval.get("baselineCoverageRatio"),
            )

        def solve_primary(k_value: int) -> McplpSolution:
            if not walking_primary:
                result = solve_for(k_value)
            else:
                assert walking_matrix is not None
                result = solve_road_multiobjective(
                    demand_weights=[float(v) for v in walking_matrix["weights"]],
                    baseline_distances=walking_matrix["baselineDistancesMeters"],
                    candidate_distances=walking_matrix["candidateDistancesMeters"],
                    candidate_candidate_distances=walking_matrix["candidateCandidateDistancesMeters"],
                    threshold_meters=threshold,
                    k=int(k_value),
                    time_limit_seconds=float(time_limit),
                    allow_travel_only=not auto_full_coverage_suppress,
                    eligible_candidates=walking_eligible_candidates,
                )
            try:
                validate_solver_solution(
                    result,
                    candidate_count=len(cands_by_index),
                    k=int(k_value),
                    eligible_candidates=walking_eligible_candidates,
                )
            except SolverResultValidationError as exc:
                raise AppError(
                    "OPTIMIZATION_FAILED",
                    f"求解器返回结果未通过校验：{exc}",
                    {"solver": result.algorithm_name, "status": result.status, "k": k_value},
                    status_code=422,
                ) from exc
            return result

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

        selected_ids, selection_method = apply_primary_selection(
            candidates=cands,
            candidates_by_index=by_index,
            solution=solution,
            walking_primary=walking_primary,
            road_model_name=ROAD_MULTI_OBJECTIVE_NAME,
        )

        # 阶段 22：旧版辅助网络诊断保留用于向后兼容；主模型已经独立使用 walkingAccessibility。
        # 对路网主模式，额外记录选中解的道路评价；不对路网主解重复求欧氏网络辅助推荐。
        if walking_primary and walking_matrix is not None:
            attach_walking_selection(
                walking_access=walking_access,
                walking_matrix=walking_matrix,
                solution=solution,
                candidates_by_index=cands_by_index,
                selected_ids=selected_ids,
                k=k,
                auto_full_coverage_suppress=auto_full_coverage_suppress,
                suppressed_basis=SUPPRESSED_FULL_COVERAGE_BASIS,
                standalone_time_limit=float(getattr(settings, "standalone_solver_time_limit_seconds", 2.0)),
            )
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
            scenarios = build_optimization_scenarios(
                requested_counts=(strategy.internal.get("whatIfCounts") or []),
                primary_count=k,
                primary_solution=solution,
                solve_primary=solve_primary,
                candidates_by_index=by_index,
                walking_primary=walking_primary,
                walking_matrix=walking_matrix,
                walking_access=walking_access,
                candidate_result=candidate_result,
                on_solution=lambda _solution: self._checkpoint(task_id),
            )
        ws.scenarios = scenarios
        ws.selection_method = selection_method

        demand_payload = build_demand_payload(demand_grid, candidate_result)
        scoring_payload = build_scoring_payload(candidate_result)
        suggested_eval = None
        if count_source == "AUTO_ESTIMATED" and walking_primary and walking_matrix is not None:
            suggested_eval = evaluate_walking_selection(
                walking_matrix,
                [int(i) for i in solution.selected_indices] if solution.has_solution else [],
            )
        recommendation = reconcile_optimization_recommendation(
            requested_count=requested_count,
            count_source=count_source,
            area_coverage_ratio=coverage.area_coverage_ratio,
            demand_coverage_ratio=candidate_result.baselineCoverageRatio,
            walking_primary=walking_primary,
            suggested_eval=suggested_eval,
            has_solution=solution.has_solution,
            selected_ids=selected_ids,
            solution_status=solution.status,
            auto_full_coverage_suppress=auto_full_coverage_suppress,
        )
        suggested_count = recommendation.suggested_count
        suggested_basis = recommendation.basis
        suggested_rationale = recommendation.rationale
        candidate_audit = build_candidate_audit(
            candidate_result,
            input_candidate_count=len(cands_by_index),
            selected_ids=selected_ids,
            solution_status=solution.status,
        )
        candidate_payload = build_candidate_payload(
            task_id=task_id,
            cands=cands,
            selected_ids=selected_ids,
            candidate_count=len(cands),
            input_candidate_count=len(cands_by_index),
            selected_facility_count=len(selected_ids),
            suggested_count=suggested_count,
            suggested_basis=suggested_basis,
            suggested_rationale=suggested_rationale,
            walking_primary=walking_primary,
            walking_access=walking_access,
            selection_method=selection_method,
            candidate_audit=candidate_audit,
            scenarios=scenarios,
            scoring_payload=scoring_payload,
            demand_payload=demand_payload,
            candidate_result=candidate_result,
            coverage=coverage,
            strategy=strategy,
            solution=solution,
            k=k,
            road_model_name=ROAD_MULTI_OBJECTIVE_NAME,
            road_model_version=ROAD_MULTI_OBJECTIVE_VERSION,
            euclidean_name=MCLP_NAME,
            euclidean_version=MCLP_VERSION,
            generated_at=utc_now_iso(),
        )
        ws.candidate_payload = candidate_payload

        warnings = build_optimization_warnings(
            base_warnings=state.get("warnings", []),
            solution=solution,
            walking_primary=walking_primary,
            facility_label=strategy.facilityLabel,
            count_source=count_source,
            suggested_count=suggested_count,
            suggested_rationale=suggested_rationale,
            k=k,
            time_limit=time_limit,
            input_candidate_count=len(cands_by_index),
            selected_count=len(selected_ids),
        )
        warnings = _merge_warnings(warnings)
        summary = build_optimization_summary(
            solution=solution,
            selection_method=selection_method,
            selected_ids=selected_ids,
            scenarios=scenarios,
        )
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
