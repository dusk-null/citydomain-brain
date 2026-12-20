"""LangGraph 工作流节点实现。

每个节点：进入时记录 currentStage 并检查协作式取消标志；只调用注册能力对应的
Application/Domain 服务；返回可序列化的部分 State 更新；重对象保存在 workspace。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import numpy as np
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import unary_union

from app.agent.graph.finalization_nodes import FinalizationNodesMixin
from app.agent.graph.state import AnalysisState
from app.agent.registry.capabilities import CapabilityRegistry
from app.agent.skills.registry import SkillRegistry
from app.application.agent_parameter_governance import ParameterGovernanceService, validate_governed_parameters
from app.application.agent_request_parsing import RequestParsingService
from app.application.map_data_service import bbox_wgs84_to_gcj02
from app.application.ports import EventPublisherPort, ExplanationPort, TaskStorePort
from app.application.report_builder import TEMPLATE_VERSION
from app.application.services import ApplicationServices
from app.application.workspace import TaskWorkspace
from app.core.exceptions import AppError, TaskCancelledError
from app.domain.dataset import UnifiedDataset
from app.domain.enums import DataMode, TaskStatus
from app.domain.events import utc_now_iso
from app.domain.facility_count import reconcile_suggested_facility_count
from app.domain.provenance import provenance_from_meta
from app.domain.task import ClarificationFieldModel, ClarificationState
from app.spatial.accessibility.network import analyze_network_accessibility, build_network_covering_matrix
from app.spatial.candidates.generator import generate_candidates
from app.spatial.coordinate.gcj02 import transform_gcj02_to_wgs84
from app.spatial.coordinate.projection import project_to_metric
from app.spatial.coverage.euclidean import (
    ALGORITHM_NAME as COVERAGE_ALGORITHM,
)
from app.spatial.coverage.euclidean import (
    ALGORITHM_VERSION as COVERAGE_VERSION,
)
from app.spatial.coverage.euclidean import (
    CoverageResult,
)
from app.spatial.demand.proxy import generate_demand_grid
from app.spatial.geometry.validator import shape_from_geojson
from app.spatial.optimization.mclp import (
    ALGORITHM_NAME as MCLP_NAME,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_VERSION as MCLP_VERSION,
)
from app.spatial.optimization.mclp import (
    McplpSolution,
)

logger = logging.getLogger(__name__)


def _merge_warnings(existing: list[str] | None, *others: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for source in [existing or [], *others]:
        if not source:
            continue
        items = [source] if isinstance(source, str) else list(source)
        for item in items:
            if not item:
                continue
            text = str(item)
            if text not in seen:
                seen.add(text)
                out.append(text)
    return out


def _dataset_points(dataset: Any) -> list[tuple[float, float]]:
    if dataset is None:
        return []
    points: list[tuple[float, float]] = []
    for feature in (dataset.geojson or {}).get("features", []):
        geom = feature.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords = geom.get("coordinates") or []
        if len(coords) >= 2:
            points.append((float(coords[0]), float(coords[1])))
    return points


def _union_metric(dataset: Any, epsg: int) -> Any:
    if dataset is None or not dataset.geojson:
        return None
    geoms = []
    for feature in dataset.geojson.get("features", []):
        geom_dict = feature.get("geometry")
        if not geom_dict:
            continue
        try:
            g = shape(geom_dict)
            if g.is_empty:
                continue
            g_metric, _ = project_to_metric(g, epsg)
            if not g_metric.is_empty and g_metric.is_valid:
                geoms.append(g_metric)
        except Exception:  # noqa: BLE001
            continue
    if not geoms:
        return None
    try:
        return unary_union(geoms)
    except Exception:  # noqa: BLE001
        return None


def _to_metric_points(points: list[tuple[float, float]], epsg: int) -> np.ndarray:
    if not points:
        return np.empty((0, 2), dtype=float)
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    rows = []
    for lng, lat in points:
        x, y = tr.transform(lng, lat)
        rows.append((x, y))
    return np.array(rows, dtype=float)


def _baseline_demand_stats(
    demand_points: list[Any],
    facilities: list[tuple[float, float]],
    epsg: int,
    threshold_meters: float,
) -> tuple[float, float, int, float]:
    """既有药店对需求代理网格的加权覆盖基线（用于仅现状/覆盖-only 场景，不生成候选点）。"""
    if not demand_points:
        return 0.0, 0.0, 0, 0.0
    demand_xy = np.array([(p.x, p.y) for p in demand_points], dtype=float)
    demand_w = np.array([p.weight for p in demand_points], dtype=float)
    total_weight = float(np.sum(demand_w))
    existing_xy = _to_metric_points(facilities, epsg)
    baseline_mask = np.zeros(len(demand_xy), dtype=bool)
    if len(existing_xy):
        radius_sq = threshold_meters * threshold_meters
        for start in range(0, len(demand_xy), 500):
            chunk = demand_xy[start : start + 500]
            diff = chunk[:, None, :] - existing_xy[None, :, :]
            dist_sq = np.sum(diff * diff, axis=2)
            baseline_mask[start : start + 500] = np.any(dist_sq <= radius_sq, axis=1)
    baseline_weight = float(np.sum(demand_w[baseline_mask])) if len(demand_w) else 0.0
    ratio = baseline_weight / total_weight if total_weight > 0 else 0.0
    return total_weight, baseline_weight, int(np.sum(baseline_mask)), ratio


def _needs_water_fallback(effective_mode: str, water_metric: Any, water_meta: dict[str, Any] | None) -> bool:
    """数据完整性策略：仅 provider 明确标记 COMPLETE 且存在精确几何时跳过近似兜底。"""
    completeness = str((water_meta or {}).get("waterCompleteness") or ("UNAVAILABLE" if water_meta is None else "UNKNOWN"))
    return effective_mode == "REAL" and (water_metric is None or completeness != "COMPLETE")


class WorkflowNodes(FinalizationNodesMixin):
    def __init__(
        self,
        *,
        task_store: TaskStorePort,
        publisher: EventPublisherPort,
        application: ApplicationServices,
        request_parsing_service: RequestParsingService,
        parameter_governance: ParameterGovernanceService,
        explainer: ExplanationPort,
        capabilities: CapabilityRegistry,
        skills: SkillRegistry,
        workspace_getter: Callable[[str], TaskWorkspace],
    ) -> None:
        self.store: TaskStorePort = task_store
        self.publisher: EventPublisherPort = publisher
        self.application = application
        self.settings = application.settings
        self.applications = application.applications
        self.map_data = application.map_data
        self.normalizer = application.normalizer
        self.request_parsing = request_parsing_service
        self.parameter_governance = parameter_governance
        self.explainer = explainer
        self.capabilities = capabilities
        self.skills = skills
        self._workspace_getter = workspace_getter

    # --------------------------------------------------------------- helpers
    def _ws(self, task_id: str) -> TaskWorkspace:
        return self._workspace_getter(task_id)

    def _checkpoint(self, task_id: str) -> None:
        if self.store.is_cancel_requested(task_id):
            raise TaskCancelledError("任务已取消：在安全检查点停止执行")

    def _enter(self, task_id: str, stage: str) -> None:
        try:
            self.store.update_task(
                task_id,
                lambda t: setattr(t, "currentStage", stage) if t.status == TaskStatus.RUNNING else None,
            )
        except KeyError as exc:
            raise TaskCancelledError("任务记录不存在（可能已取消并清理）") from exc
        self._checkpoint(task_id)

    def _require(self, name: str, context: dict[str, Any]) -> None:
        result = self.capabilities.check(name, context)
        if not result["satisfied"]:
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"能力 {name} 的执行前置条件不满足：缺少 {result['missing'] or result.get('disabledReason')}",
                {"capability": result},
                status_code=422,
            )

    def _compute_network_access(
        self,
        task_id: str,
        ws: TaskWorkspace,
        *,
        threshold: float,
        epsg: int,
        existing_xy: np.ndarray,
        candidate_xy: np.ndarray | None = None,
        selected_indices: list[int] | None = None,
        data_mode: str = "REAL",
    ) -> dict[str, Any]:
        """阶段 22：基于真实 OSM 道路几何的网络最短路径可达性（辅助指标，不替换欧氏主解）。"""
        demand_grid = ws.demand_grid
        roads = ws.datasets.get("roads")
        if demand_grid is None or roads is None:
            ws.network_access = {"available": False, "status": "NO_ROAD_OR_DEMAND", "warnings": ["缺少道路或需求网格，未计算网络可达性"]}
            return ws.network_access
        try:
            points = demand_grid.points
            ws.network_access = analyze_network_accessibility(
                roads_geojson=roads.geojson,
                epsg=epsg,
                demand_xy=np.asarray([(p.x, p.y) for p in points], dtype=float) if points else np.empty((0, 2), dtype=float),
                demand_weights=np.asarray([p.weight for p in points], dtype=float) if points else np.empty(0, dtype=float),
                facility_xy=existing_xy,
                candidate_xy=candidate_xy if candidate_xy is not None else np.empty((0, 2), dtype=float),
                selected_indices=selected_indices or [],
                threshold_meters=float(threshold),
                data_mode=data_mode,
            )
        except Exception as exc:  # noqa: BLE001 - 辅助指标失败不阻断主流程，必须披露
            logger.warning("网络可达性分析失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
            ws.network_access = {
                "available": False,
                "status": "NETWORK_ACCESS_FAILED",
                "warnings": [f"网络可达性分析失败（{type(exc).__name__}），主流程仍使用欧氏覆盖口径"],
            }
        return ws.network_access

    def _solve_network_mclp(
        self,
        task_id: str,
        ws: TaskWorkspace,
        *,
        threshold: float,
        epsg: int,
        existing_xy: np.ndarray,
        candidate_result: Any,
        primary_solution: McplpSolution,
        k: int,
        time_limit: float,
        data_mode: str,
    ) -> None:
        """阶段 22：网络最短路径口径的增量 MCLP 辅助模型（与欧氏主解并列披露，不替换主解）。"""
        network_access = ws.network_access or {"available": False, "status": "NOT_AVAILABLE"}
        if not network_access.get("available"):
            network_access["optimization"] = {"available": False, "status": "SKIPPED_NO_NETWORK_ACCESS", "message": "无可用道路网络可达性，未运行网络 MCLP"}
            ws.network_access = network_access
            return
        cands = sorted(candidate_result.candidates, key=lambda c: c.index)
        if not cands:
            network_access["optimization"] = {"available": False, "status": "SKIPPED_NO_CANDIDATES", "message": "没有候选点，未运行网络 MCLP"}
            ws.network_access = network_access
            return
        pool_limit = 40
        pool = sorted(
            sorted(range(len(cands)), key=lambda i: (-cands[i].score, cands[i].index))[:pool_limit]
        )
        if primary_solution.has_solution:
            pool = sorted({*pool, *[int(i) for i in primary_solution.selected_indices if 0 <= int(i) < len(cands)]})
        candidate_xy = np.asarray([(c.x, c.y) for c in cands], dtype=float)
        matrix = build_network_covering_matrix(
            roads_geojson=ws.datasets["roads"].geojson,
            epsg=epsg,
            demand_xy=np.asarray([(p.x, p.y) for p in ws.demand_grid.points], dtype=float),
            facility_xy=existing_xy,
            candidate_xy=candidate_xy,
            candidate_indices=pool,
            threshold_meters=float(threshold),
        )
        if not matrix.get("available") or not matrix.get("poolIndices"):
            network_access["optimization"] = {
                "available": False,
                "status": "SKIPPED_NO_NETWORK_MATCH",
                "message": "道路网络节点吸附失败或候选池为空，未运行网络 MCLP",
                "warnings": matrix.get("warnings") or [],
            }
            ws.network_access = network_access
            return
        demand_weights = [float(p.weight) for p in ws.demand_grid.points]
        baseline_mask = matrix.get("baselineMask") or []
        weights = [0.0 if (idx < len(baseline_mask) and baseline_mask[idx]) else w for idx, w in enumerate(demand_weights)]
        try:
            skill_result = self.skills.execute(
                "optimization.solve_mclp",
                {
                    "weights": weights,
                    "covering": matrix["covering"],
                    "k": int(k),
                    "timeLimitSeconds": float(time_limit),
                    "candidateCount": len(pool),
                },
                services=self.application,
                preconditions={},
            )
            self._audit_skill(task_id, "run_optimization_network", skill_result)
            if not skill_result.success or not isinstance(skill_result.output, dict):
                raise AppError("NETWORK_MCLP_FAILED", f"网络 MCLP 求解工具失败：{(skill_result.error or {}).get('message', '未知错误')}", {"skill": "optimization.solve_mclp"}, status_code=422)
            summary = skill_result.output["solution"]
            selected_pool_positions = [int(v) for v in summary.get("selectedIndices", [])]
            selected_cand_indices = [int(pool[i]) for i in selected_pool_positions if 0 <= i < len(pool)]
            selected_ids = [cands[i].candidateId for i in selected_cand_indices]
            total_weight = float(sum(demand_weights))
            baseline_weight = float(sum(w for idx, w in enumerate(demand_weights) if idx < len(baseline_mask) and baseline_mask[idx]))
            covered = {idx for idx, flag in enumerate(baseline_mask) if flag}
            for pos in selected_pool_positions:
                if 0 <= pos < len(matrix["coveredByCandidate"]):
                    covered.update(matrix["coveredByCandidate"][pos])
            after_weight = float(sum(demand_weights[i] for i in covered if i < len(demand_weights)))
            network_access["optimization"] = {
                "available": True,
                "status": str(summary.get("status")),
                "hasSolution": bool(summary.get("hasSolution")),
                "objectiveValue": summary.get("objectiveValue"),
                "selectedCandidateIndices": selected_cand_indices,
                "selectedCandidateIds": selected_ids,
                "selectedCount": len(selected_ids),
                "k": k,
                "gap": summary.get("gap"),
                "solveTimeMs": summary.get("solveTimeMs"),
                "candidatePoolCount": len(pool),
                "candidatePoolLimit": pool_limit,
                "demandSnapRatio": matrix.get("demandSnapRatio"),
                "candidateSnapRatio": matrix.get("candidateSnapRatio"),
                "baselineNetworkCoverageRatio": round(baseline_weight / total_weight, 6) if total_weight > 0 else 0.0,
                "networkCoverageRatio": round(after_weight / total_weight, 6) if total_weight > 0 else 0.0,
                "networkImprovement": round((after_weight - baseline_weight) / total_weight, 6) if total_weight > 0 else 0.0,
                "message": str(summary.get("message") or ""),
                "warnings": matrix.get("warnings") or [],
                "model": "NETWORK_INCREMENTAL_MCLP_CP_SAT",
                "note": "网络 MCLP 以道路最短路径长度≤服务半径判定覆盖；权重为需求代理权重（非人口）；候选池最多前 40 个单点评分候选（含主解），是辅助对照模型，主推荐仍为欧氏主解。",
            }
        except Exception as exc:  # noqa: BLE001 - 辅助模型失败不阻断主流程，显式披露
            logger.warning("网络 MCLP 求解失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
            network_access["optimization"] = {"available": False, "status": "NETWORK_MCLP_FAILED", "message": f"{type(exc).__name__}: {exc}"}
        ws.network_access = network_access

    def _audit_skill(self, task_id: str, stage: str, result: Any) -> None:
        """阶段 15：为任务图中经 SkillRegistry 实际执行的工具追加 task audit `skill_call` 记录。"""
        self.store.append_audit(
            task_id,
            {
                "stage": stage,
                "kind": "skill_call",
                "skill": result.name,
                "skillVersion": result.version,
                "status": result.status,
                "attempts": result.attempts,
                "elapsedMs": round(float(result.elapsed_ms), 3),
                "error": result.error,
                "outputKeys": sorted(result.output.keys()) if isinstance(result.output, dict) else [],
                "model": None,
                "temperature": None,
                "seed": None,
                "promptVersion": None,
                "rawOutput": None,
                "tokenUsage": None,
                "validation": {"status": result.status, "errors": []},
            },
        )

    # =========================================================== workflow nodes
    def parse_intent(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "PARSING_INTENT")
        parse_result = self.request_parsing.parse(state.get("user_prompt", ""), state.get("application_type", "PHARMACY"))
        parsed = parse_result.parsed
        # 审计：与 ConversationNodes/AgentParseService 共用同一解析审计结构
        self.store.append_audit(task_id, {"stage": "parse_intent", "kind": "llm_parse", **parse_result.llm_audit})
        if not parse_result.supported:
            raise AppError(
                "UNSUPPORTED_APPLICATION",
                parse_result.unsupported_reason or parsed.unsupportedReason or "当前版本仅支持药店（PHARMACY）场景",
                {"applicationType": "UNSUPPORTED", "requestedApplicationType": state.get("application_type")},
                status_code=422,
            )
        warnings = list(state.get("warnings", []))
        if parse_result.parse_warning:
            warnings.append(parse_result.parse_warning)
        parsed_intent = {
            "applicationType": "PHARMACY",
            "goal": parsed.goal,
            "confidence": float(parsed.confidence),
            "source": parse_result.parse_source,
            "extracted": {
                "newFacilityCount": parsed.newFacilityCount,
                "serviceThresholdMeters": parsed.serviceThresholdMeters,
            },
        }
        self.store.update_task(task_id, lambda t: setattr(t, "warnings", list(warnings)))
        return {"parsed_intent": parsed_intent, "parse_source": parse_result.parse_source, "warnings": _merge_warnings(warnings)}

    def extract_parameters(self, state: AnalysisState) -> dict[str, Any]:
        self._checkpoint(state["task_id"])
        carried = self.store.get_parsed_config(state["task_id"])
        extracted = self.parameter_governance.extraction_from_task(
            parsed_intent=state.get("parsed_intent"),
            carried_parsed=carried,
        )
        return {"extracted_parameters": extracted}

    def resolve_parameters(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "RESOLVING_PARAMETERS")
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        explicit = self.store.get_explicit_config(task_id)
        auto = self.store.get_auto_config(task_id)
        governed = self.parameter_governance.resolve_parameters(
            strategy,
            explicit=explicit,
            parsed=state.get("extracted_parameters", {}),
            auto=auto,
            auto_estimate_count=False,
            explicit_errors_as_clarifications=False,
        )
        if governed.explicit_errors:
            raise AppError(
                "ANALYSIS_CONFIG_INVALID",
                "显式参数不合法：" + "；".join(f"{k}: {v}" for k, v in governed.explicit_errors.items()),
                {"errors": governed.explicit_errors},
                status_code=422,
            )
        parameters_api = governed.parameters
        clarifications = governed.clarifications
        self.store.update_task(
            task_id,
            lambda t: setattr(t, "parameters", {k: v.model_copy(deep=True) for k, v in governed.parameter_models.items()}),
        )
        self.publisher.publish(
            task_id,
            "parameter_resolution_completed",
            {
                "parameters": parameters_api,
                "clarifications": clarifications,
                "needsClarification": governed.awaiting_clarification,
                "precedence": "USER_EXPLICIT > LLM_PARSED > AUTO_ESTIMATED > APPLICATION_DEFAULT",
            },
        )
        return {
            "parameters": parameters_api,
            "clarifications": clarifications,
            "awaiting_clarification": governed.awaiting_clarification,
        }

    def validate_parameters(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._checkpoint(task_id)
        if state.get("awaiting_clarification"):
            return {}
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        parameters = state.get("parameters", {})
        errors = validate_governed_parameters(strategy, parameters, require_all=True)
        if errors:
            raise AppError("ANALYSIS_CONFIG_INVALID", "参数校验失败", {"errors": errors}, status_code=422)
        return {}

    def check_clarification(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        if state.get("awaiting_clarification"):
            self._enter(task_id, "WAITING_CLARIFICATION")
            message = "缺少必要参数或参数需要确认，请补充后继续任务"
            fields = [ClarificationFieldModel(**f) for f in state.get("clarifications", [])]
            self.store.update_task(
                task_id,
                lambda t: setattr(t, "clarification", ClarificationState(fields=fields, message=message)),
            )
            self.publisher.publish(
                task_id,
                "clarification_required",
                {"message": message, "fields": state.get("clarifications", []), "taskStatus": "WAITING_CLARIFICATION"},
            )
            return {}
        return {}

    def plan_capabilities(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "PLANNING")
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        # 规划阶段仅检查静态前置条件；执行节点会按真实数据再次检查
        plan_context: dict[str, Any] = {}
        for cap in self.capabilities.capabilities.values():
            for req in cap.requires:
                plan_context.setdefault(req, True)
        plan = self.capabilities.plan(plan_context)
        plan["strategy"] = {
            "applicationType": strategy.applicationType,
            "version": strategy.version,
            "configVersion": strategy.configVersion,
        }
        plan["note"] = "规划阶段的 capabilities.selected 为静态注册结果；各执行节点在运行前再次检查真实前置条件"
        return {"algorithm_plan": plan}

    def acquire_region_data(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "ACQUIRING_REGION")
        region = self.store.get_region(state["region_id"])
        if region is None:
            raise AppError("REGION_NOT_FOUND", f"区域不存在或已过期：{state['region_id']}", {"regionId": state["region_id"]}, 404)
        ws = self._ws(task_id)
        ws.region = region
        # 阶段 16：地图视图定位（center/bbox）改由白名单 Skill `map.locate_region`（Registry）提供；算法=RegionService.get_region。
        viewport_result = self.skills.execute(
            "map.locate_region",
            {"regionId": region.regionId},
            services=self.application,
            preconditions={},
        )
        self._audit_skill(task_id, "acquire_region_data", viewport_result)
        if not viewport_result.success or not isinstance(viewport_result.output, dict):
            error = viewport_result.error or {}
            raise AppError(
                "REGION_VIEWPORT_UNAVAILABLE",
                f"地图区域定位工具执行失败：{error.get('message', '未知错误')}",
                {"skill": "map.locate_region", "error": error},
                status_code=422,
            )
        viewport = viewport_result.output
        region_type = region.regionType.value if hasattr(region.regionType, "value") else str(region.regionType)
        resolved = {
            "regionId": region.regionId,
            "regionType": region_type,
            "geometryType": region.geometryType,
            "name": region.name,
            "city": region.city,
            "areaSquareMeters": region.areaSquareMeters,
            "centroid": viewport["center"],
            "bbox": viewport["bbox"],
            "source": region.source,
            "sourceProvider": region.sourceProvider,
            "sourceCoordinateSystem": region.sourceCoordinateSystem,
            "coordinateSystem": "WGS84",
            "internalCrs": region.internalCrs,
            "metricCrs": region.metricCrs,
            "transformationApplied": region.transformationApplied,
            "repairOperations": region.repairOperations,
            "warnings": region.warnings,
        }
        self.publisher.publish(task_id, "region_resolved", resolved)
        return {
            "region_resolved": resolved,
            "warnings": _merge_warnings(state.get("warnings"), region.warnings),
        }

    def normalize_spatial_data(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "ACQUIRING_DATA")
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        ws = self._ws(task_id)
        region = ws.region
        if region is None:
            raise AppError("REGION_NOT_FOUND", "区域上下文丢失", status_code=500)
        requested = DataMode(state.get("requested_data_mode", "REAL"))
        self.publisher.publish(
            task_id,
            "data_acquisition_started",
            {"requestedDataMode": requested.value, "applicationType": strategy.applicationType},
        )
        outcome = self.map_data.acquire(region, requested, strategy)
        self._checkpoint(task_id)
        self.store.update_task(
            task_id,
            lambda t: (
                setattr(t, "effectiveDataMode", DataMode(outcome.effective_mode.value)),
                setattr(t, "dataModeFallback", outcome.fallback),
            ),
        )
        raw_metadata = [ds.metadata() for ds in outcome.datasets.values()]
        self.publisher.publish(
            task_id,
            "data_acquisition_completed",
            {
                "requestedDataMode": outcome.requested_mode.value,
                "effectiveDataMode": outcome.effective_mode.value,
                "fallback": outcome.fallback,
                "datasets": raw_metadata,
                "timings": outcome.timings,
                "warnings": outcome.warnings,
            },
        )

        self._enter(task_id, "NORMALIZING_DATA")
        ws.acquisition = outcome
        # 阶段 13：空间数据标准化改由白名单 Skill `spatial.normalize`（Registry）执行；
        # 内部仍调用同一 SpatialNormalizer.normalize_all（坐标统一/裁剪/几何有效性处理），输出重建为 UnifiedDataset。
        raw_payload = {key: ds.model_dump(mode="json") for key, ds in outcome.datasets.items()}
        skill_result = self.skills.execute(
            "spatial.normalize",
            {"regionId": region.regionId, "datasets": raw_payload},
            services=self.application,
            preconditions={},
        )
        self._audit_skill(task_id, "normalize_spatial_data", skill_result)
        if not skill_result.success or not isinstance(skill_result.output, dict):
            error = skill_result.error or {}
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"空间标准化工具执行失败：{error.get('message', '未知错误')}",
                {"skill": "spatial.normalize", "error": error},
                status_code=422,
            )
        try:
            normalized = {key: UnifiedDataset.model_validate(value) for key, value in skill_result.output["datasets"].items()}
        except Exception as exc:  # noqa: BLE001
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"空间标准化工具输出无法解析为 UnifiedDataset：{type(exc).__name__}",
                {"skill": "spatial.normalize"},
                status_code=500,
            ) from exc
        self._checkpoint(task_id)
        ws.datasets = normalized
        meta = [ds.metadata() for ds in normalized.values()]
        warnings = _merge_warnings(
            state.get("warnings"),
            outcome.warnings,
            [w for ds in normalized.values() for w in ds.warnings],
        )
        pharmacies = normalized.get("pharmacies")
        if pharmacies is None or pharmacies.feature_count == 0:
            raise AppError(
                "DATA_INSUFFICIENT",
                "按分析区域裁剪后未匹配到任何药店 POI，无法进行覆盖分析；未使用模拟数据替代",
                {"datasetId": pharmacies.dataset_id if pharmacies else None, "regionId": region.regionId},
                status_code=422,
            )
        self.publisher.publish(
            task_id,
            "spatial_data_normalized",
            {
                "coordinateSystem": "WGS84",
                "internalCrs": "EPSG:4326",
                "datasets": meta,
                "featureCounts": {key: ds.feature_count for key, ds in normalized.items()},
                "warnings": warnings,
            },
        )
        self.store.update_task(task_id, lambda t: setattr(t, "warnings", list(warnings)))
        return {
            "effective_data_mode": outcome.effective_mode.value,
            "dataset_refs": [ds.dataset_id for ds in normalized.values()],
            "warnings": warnings,
        }

    def detect_environment(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "DETECTING_ENVIRONMENT")
        ws = self._ws(task_id)
        self._require("environment_detection", {"region": ws.region is not None, "datasets": bool(ws.datasets)})
        outcome = ws.acquisition
        # 阶段 11：环境诊断改由白名单 Skill `environment.detect`（Registry）执行；toolbox 仍调用同一 analyze_environment 算法。
        datasets_payload = {key: dataset.model_dump(mode="json") for key, dataset in ws.datasets.items()}
        skill_result = self.skills.execute(
            "environment.detect",
            {
                "regionId": ws.region.regionId,
                "datasets": datasets_payload,
                "networkStats": outcome.network_stats if outcome else None,
                "networkDiagnosticsReason": outcome.network_diagnostics_reason if outcome else None,
                "dataMode": state.get("effective_data_mode", "REAL"),
            },
            services=self.application,
            preconditions={},
        )
        self._audit_skill(task_id, "detect_environment", skill_result)
        if not skill_result.success or not isinstance(skill_result.output, dict):
            error = skill_result.error or {}
            raise AppError(
                "ENVIRONMENT_DETECTION_FAILED",
                f"环境感知工具执行失败：{error.get('message', '未知错误')}",
                {"skill": "environment.detect", "error": error},
                status_code=422,
            )
        environment = skill_result.output["environment"]
        ws.environment = environment
        warnings = _merge_warnings(state.get("warnings"), environment.get("warnings"))
        self.publisher.publish(
            task_id,
            "environment_detected",
            {"summary": environment.get("summary"), "environment": environment},
        )
        return {"environment_summary": environment, "warnings": warnings}

    def select_algorithm(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "SELECTING_ALGORITHM")
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        ws = self._ws(task_id)
        availability = {
            "region": ws.region is not None,
            "datasets": bool(ws.datasets),
            "pharmacies": bool(ws.datasets.get("pharmacies") and ws.datasets["pharmacies"].feature_count > 0),
            "threshold": state.get("parameters", {}).get("serviceThresholdMeters", {}).get("effectiveValue") is not None,
        }
        self._require("euclidean_coverage", availability)
        internal = strategy.internal
        settings = self.settings
        algorithms = {
            "coverage": {
                "name": COVERAGE_ALGORITHM,
                "version": COVERAGE_VERSION,
                "role": "覆盖分析",
                "config": {
                    "distanceType": "EUCLIDEAN",
                    "thresholdMeters": state.get("parameters", {}).get("serviceThresholdMeters", {}).get("effectiveValue"),
                    "bufferResolution": internal.get("bufferResolution", 16),
                    "metricCrs": ws.region.metricCrs,
                },
                "reason": "药店服务半径阈值已校验；MVP 采用明确标注的欧氏距离缓冲区覆盖，网络覆盖未启用",
            },
            "scoring": {
                "name": "SINGLE_POINT_WEIGHTED_SCORE",
                "version": strategy.scoring_version,
                "role": "候选点单点评分",
                "config": {
                    "weights": strategy.weights,
                    "weightsVersion": strategy.scoring_version,
                    "note": "缺失维度标记不可用并对有效维度重新归一化；单点评分不是组合最优",
                },
            },
            "optimization": {
                "name": MCLP_NAME,
                "version": MCLP_VERSION,
                "role": "组合优化",
                "config": {
                    "k": state.get("parameters", {}).get("newFacilityCount", {}).get("effectiveValue"),
                    "timeLimitSeconds": settings.mclp_time_limit_seconds,
                    "numSearchWorkers": 1,
                    "objective": "maximize sum_i w_i y_i（仅未覆盖代理需求权重）",
                },
                "reason": "用户要求推荐新增设施且参数校验通过；从候选集合做 MCLP 组合优化，输出 k 个设施不采用单点评分前 k",
            },
            "environment": {
                "name": "ENVIRONMENT_SUMMARY",
                "version": "1.0.0",
                "role": "环境诊断",
                "config": {"networkType": "walking", "networkCoverageEnabled": False},
            },
            "explanation": {
                "name": "EVIDENCE_TEMPLATE",
                "version": TEMPLATE_VERSION,
                "role": "证据化报告",
                "config": {
                    "llmPolishAllowed": bool(self.explainer.llm_available),
                    "groundingCheck": "数字必须出现在结构化证据中",
                },
            },
        }
        if state.get("parameters", {}).get("newFacilityCount", {}).get("effectiveValue") == 0:
            algorithms["scoring"]["reason"] = "仅分析现状（newFacilityCount=0）：不生成候选点，不启用单点评分"
            algorithms["optimization"]["reason"] = "仅分析现状（newFacilityCount=0）：不启用候选点生成与 MCLP 组合优化"
            algorithms["optimization"]["config"]["k"] = 0
        plan = dict(state.get("algorithm_plan") or {})
        plan["algorithms"] = algorithms
        plan["networkCoverage"] = {
            "enabled": False,
            "reason": self.capabilities.get("network_coverage").disabled_reason,
        }
        plan["runtimePreconditions"] = {
            "euclidean_coverage": self.capabilities.check("euclidean_coverage", availability),
        }
        self.publisher.publish(
            task_id,
            "algorithm_selected",
            {
                "coverage": algorithms["coverage"],
                "scoring": algorithms["scoring"],
                "optimization": algorithms["optimization"],
                "networkCoverage": plan["networkCoverage"],
            },
        )
        return {"algorithm_plan": plan}

    def run_coverage_analysis(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "COVERAGE_ANALYSIS")
        ws = self._ws(task_id)
        region = ws.region
        if region is None or not ws.datasets.get("pharmacies"):
            raise AppError("SPATIAL_ANALYSIS_FAILED", "覆盖分析缺少区域或药店数据", status_code=422)
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        threshold = float(state["parameters"]["serviceThresholdMeters"]["effectiveValue"])
        # 阶段 12：覆盖分析改由白名单 Skill `coverage.euclidean`（Registry）执行；
        # includeGeometry=true 返回米制 GeoJSON 以重建既有 CoverageResult，供后续候选/MCLP 使用（不改变算法）。
        skill_result = self.skills.execute(
            "coverage.euclidean",
            {
                "regionId": region.regionId,
                "pharmaciesDataset": ws.datasets["pharmacies"].model_dump(mode="json"),
                "thresholdMeters": threshold,
                "bufferResolution": int(strategy.internal.get("bufferResolution", 16)),
                "includeGeometry": True,
            },
            services=self.application,
            preconditions={},
        )
        self._audit_skill(task_id, "run_coverage_analysis", skill_result)
        if not skill_result.success or not isinstance(skill_result.output, dict):
            error = skill_result.error or {}
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"覆盖分析工具执行失败：{error.get('message', '未知错误')}",
                {"skill": "coverage.euclidean", "error": error},
                status_code=422,
            )
        skill_out = skill_result.output
        metrics = dict(skill_out["metrics"])
        try:
            coverage = CoverageResult(
                metric_epsg=int(skill_out["metricEpsg"]),
                threshold_meters=float(skill_out["thresholdMeters"]),
                region_area_square_meters=float(metrics["regionAreaSquareMeters"]),
                covered_area_square_meters=float(metrics["coveredAreaSquareMeters"]),
                uncovered_area_square_meters=float(metrics["uncoveredAreaSquareMeters"]),
                area_coverage_ratio=float(metrics["areaCoverageRatio"]),
                facility_count=int(skill_out["facilityCount"]),
                facility_buffer_count=int(skill_out["facilityBufferCount"]),
                region_metric=shape(skill_out["regionGeoJson"]),
                coverage_metric=shape(skill_out["coverageGeoJson"]),
                uncovered_metric=shape(skill_out["uncoveredGeoJson"]),
                buffer_resolution=int(skill_out["bufferResolution"]),
                metric_bounds=tuple(float(v) for v in skill_out["metricBounds"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"覆盖分析工具输出无法重建 CoverageResult：{type(exc).__name__}",
                {"skill": "coverage.euclidean"},
                status_code=500,
            ) from exc
        self._checkpoint(task_id)
        ws.coverage = coverage
        metrics = coverage.metrics()
        self.publisher.publish(task_id, "coverage_analysis_completed", {"metrics": metrics})
        return {"coverage_metrics": metrics}

    def _amap_water_exclusion_metric(self, ws: TaskWorkspace, epsg: int, radius_meters: float) -> Any | None:
        """OSM 水系缺失时，用高德公园/湖泊 POI + 半径缓冲区做候选点排除近似。

        仅作为明显水域/公园的保守避让，不等同真实水体边界；失败时返回 None 由调用方显式披露。
        """
        region = ws.region
        if region is None or len(region.bbox) != 4:
            return None
        bbox_gcj = bbox_wgs84_to_gcj02(tuple(region.bbox))  # type: ignore[arg-type]
        buffers: list[Any] = []
        for keyword in ("公园", "湖泊", "水库", "湿地"):
            try:
                dataset = self.map_data.fetch_water_risk_pois(keyword, bbox_gcj, max_pages=1)
            except Exception as exc:  # noqa: BLE001 - 兜底失败不影响主流程，只少一层候选过滤并披露
                logger.warning("高德公园/水域 POI 兜底查询失败 keyword=%s: %s: %s", keyword, type(exc).__name__, exc)
                continue
            if dataset is None or not dataset.geojson:
                continue
            for feature in dataset.geojson.get("features", []) or []:
                geom = (feature or {}).get("geometry") or {}
                coords = geom.get("coordinates")
                if geom.get("type") != "Point" or not isinstance(coords, list) or len(coords) < 2:
                    continue
                try:
                    wgs_lng, wgs_lat = transform_gcj02_to_wgs84(float(coords[0]), float(coords[1]))
                    point_metric, _ = project_to_metric(shape({"type": "Point", "coordinates": [wgs_lng, wgs_lat]}), epsg)
                    if not point_metric.is_empty:
                        buffers.append(point_metric.buffer(max(1.0, radius_meters), quad_segs=12))
                except Exception:  # noqa: BLE001 - 单个 POI 坐标异常跳过
                    continue
        if not buffers:
            return None
        try:
            return unary_union(buffers)
        except Exception:  # noqa: BLE001
            return None

    def generate_candidates(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "GENERATING_CANDIDATES")
        ws = self._ws(task_id)
        region = ws.region
        coverage = ws.coverage
        if region is None or coverage is None:
            raise AppError("SPATIAL_ANALYSIS_FAILED", "候选点生成缺少覆盖分析结果", status_code=422)
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        internal = strategy.internal
        self._require(
            "candidate_scoring",
            {"region": True, "datasets": bool(ws.datasets), "uncovered_area": True, "demand_grid": True},
        )
        epsg = coverage.metric_epsg
        facilities = _dataset_points(ws.datasets["pharmacies"])
        anchors = _dataset_points(ws.datasets.get("demand_anchors"))
        region_geom = shape_from_geojson(region.geometry)
        threshold = float(state["parameters"]["serviceThresholdMeters"]["effectiveValue"])
        effective_mode = str(state.get("effective_data_mode") or "REAL")

        demand_grid = generate_demand_grid(
            region_geom,
            spacing_meters=float(internal.get("demandGridMeters", 250.0)),
            max_points=int(internal.get("maxDemandPoints", 1800)),
            anchors_lnglat=anchors if anchors else None,
            anchor_influence_radius_meters=float(internal.get("demandAnchorInfluenceRadiusMeters", 800.0)),
            weight_floor=float(internal.get("demandWeightFloor", 0.25)),
            anchor_source_label=("MOCK 演示需求锚点密度代理（模拟生成，非真实数据、非人口数据）" if effective_mode == "MOCK" else None),
            epsg=epsg,
            check_cancel=lambda: self._checkpoint(task_id),
        )
        ws.demand_grid = demand_grid
        self._checkpoint(task_id)
        k = int(state["parameters"]["newFacilityCount"]["effectiveValue"])
        # 阶段 22：生成需求代理网格后，用真实 OSM 道路几何计算现状网络最短路径可达性（k=0 也保留）
        self._compute_network_access(
            task_id,
            ws,
            threshold=threshold,
            epsg=epsg,
            existing_xy=_to_metric_points(facilities, epsg),
            data_mode=str(state.get("effective_data_mode") or "REAL"),
        )

        if k == 0:
            # 仅分析现状（newFacilityCount=0）：生成需求代理基线，但不生成候选点、不做单点评分与 MCLP
            total_weight, baseline_weight, baseline_points, baseline_ratio = _baseline_demand_stats(
                demand_grid.points, facilities, epsg, threshold
            )
            demand_payload = {
                "basis": demand_grid.basis,
                "basisLabel": demand_grid.basis_label,
                "isProxy": True,
                "notPopulation": True,
                "demandPointCount": len(demand_grid.points),
                "spacingMeters": round(demand_grid.spacing_meters, 2),
                "anchorCount": demand_grid.anchor_count,
                "totalDemandWeight": round(total_weight, 6),
                "totalUncoveredWeight": round(max(0.0, total_weight - baseline_weight), 6),
                "baselineCoveredWeight": round(baseline_weight, 6),
                "baselineCoveredPoints": baseline_points,
                "baselineCoverageRatio": round(baseline_ratio, 6),
                "warnings": list(demand_grid.warnings),
            }
            scoring_payload = {
                "version": strategy.scoring_version,
                "weightsOriginal": strategy.weights,
                "weightsApplied": {},
                "unavailableDimensions": [],
                "note": "仅分析现状（newFacilityCount=0）：未生成候选点、未启用单点评分与组合优化",
            }
            candidate_payload = {
                "taskId": task_id,
                "coordinateSystem": "WGS84",
                "coordinateSemantic": "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）",
                "items": [],
                "candidateCount": 0,
                "suggestedFacilityCount": 0,
                "selectedFacilityCount": 0,
                "candidateAudit": {
                    "rawCandidateCount": None,
                    "afterRegionFilterCount": None,
                    "afterConstraintFilterCount": None,
                    "afterDeduplicationCount": None,
                    "afterGeometryValidationCount": None,
                    "finalCandidateCount": 0,
                    "mclpInputCandidateCount": None,
                    "mclpSelectedCount": None,
                    "filterReasonCounts": {},
                    "stages": [
                        {"stage": "RAW_GENERATION", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                        {"stage": "MCLP_INPUT", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                        {"stage": "MCLP_SELECTION", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                    ],
                    "notes": "newFacilityCount=0 的用户显式覆盖-only分析：候选生成与 MCLP 均未执行，未执行阶段为 null。",
                },
                "selectionMethod": "NONE_COVERAGE_ONLY",
                "algorithmName": MCLP_NAME,
                "algorithmVersion": MCLP_VERSION,
                "optimizationStatus": "SKIPPED_COVERAGE_ONLY",
                "optimizationSummary": None,
                "optimizationMessage": "newFacilityCount=0：仅分析现状覆盖，不启用候选点生成与组合优化",
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "requestedFacilityCount": 0,
                "whatIf": [],
                "coverageOnly": True,
                "scoring": scoring_payload,
                "demandGrid": demand_payload,
                "baselineCoverageRatio": round(baseline_ratio, 6),
                "limitations": list(strategy.disclaimers),
                "generatedAt": utc_now_iso(),
            }
            ws.candidate_result = None
            ws.candidate_payload = candidate_payload
            ws.selection_method = "NONE_COVERAGE_ONLY"
            warnings = _merge_warnings(state.get("warnings"), demand_grid.warnings)
            self.publisher.publish(
                task_id,
                "candidates_generated",
                {
                    "candidateCount": 0,
                    "skipped": True,
                    "coverageOnly": True,
                    "reason": "newFacilityCount=0：仅分析现状，不启用候选点生成与选址评分",
                    "demandGrid": demand_payload,
                    "scoring": scoring_payload,
                },
            )
            return {
                "candidates_summary": {
                    "candidateCount": 0,
                    "skipped": True,
                    "coverageOnly": True,
                    "singlePointTopIds": [],
                    "scoring": scoring_payload,
                    "demandGrid": demand_payload,
                },
                "warnings": warnings,
            }

        water_metric = _union_metric(ws.datasets.get("waterways"), epsg)
        roads_metric = _union_metric(ws.datasets.get("roads"), epsg)
        fallback_water_warnings: list[str] = []
        water_dataset = ws.datasets.get("waterways")
        water_meta = (water_dataset.meta if water_dataset is not None else {}) or {}
        water_completeness = str(water_meta.get("waterCompleteness") or ("UNAVAILABLE" if water_dataset is None else "UNKNOWN"))
        # 不能因为存在一条河流就认为整个区域水体完整：只有 provider 明确返回 COMPLETE 才跳过近似兜底。
        needs_water_fallback = _needs_water_fallback(str(state.get("effective_data_mode") or "REAL"), water_metric, water_meta)
        if needs_water_fallback:
            fallback_radius = float(internal.get("waterPoiFallbackRadiusMeters", 250.0))
            fallback_metric = self._amap_water_exclusion_metric(ws, epsg, fallback_radius)
            if fallback_metric is not None:
                had_exact_water = water_metric is not None and not water_metric.is_empty
                water_metric = unary_union([water_metric, fallback_metric]) if had_exact_water else fallback_metric
                fallback_water_warnings.append(
                    f"OSM 水系数据{'不完整' if had_exact_water else '缺失或为空'}（completeness={water_completeness}）："
                    f"已{'额外' if had_exact_water else ''}用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带作为候选点水体排除近似"
                    "（只用于避开明显公园/湖面，不等同真实水体边界；近似范围不等同精确湖泊边界）"
                )
                if water_dataset is not None:
                    updated_meta = dict(water_meta)
                    updated_meta["waterFallbackApplied"] = True
                    updated_meta["approximateWaterExclusion"] = True
                    provenance = dict(updated_meta.get("provenance") or {})
                    if provenance:
                        provenance["approximate"] = True
                        provenance["degradationReason"] = "；".join(
                            part for part in (str(provenance.get("degradationReason") or ""), fallback_water_warnings[-1]) if part
                        )
                        updated_meta["provenance"] = provenance
                    water_dataset.meta = updated_meta
                    water_dataset.warnings = [*water_dataset.warnings, fallback_water_warnings[-1]]
                    water_dataset.quality_status = "DEGRADED" if water_dataset.feature_count > 0 else "INSUFFICIENT"
            else:
                fallback_water_warnings.append(
                    f"OSM 水系数据不完整或缺失（completeness={water_completeness}）且高德公园/湖泊 POI 兜底无可用约束："
                    "候选点未完整执行水体排除，可能落在湖区/公园，须实地核查"
                )
        candidate_result = generate_candidates(
            uncovered_metric=coverage.uncovered_metric,
            epsg=epsg,
            existing_lnglat=facilities,
            demand_points=demand_grid.points,
            threshold_meters=threshold,
            grid_spacing_meters=float(internal.get("candidateGridMeters", 500.0)),
            max_candidates=int(internal.get("maxCandidates", 80)),
            min_distance_to_existing_meters=float(internal.get("minDistanceToExistingMeters", 80.0)),
            water_exclusion_buffer_meters=float(internal.get("waterExclusionBufferMeters", 30.0)),
            water_metric=water_metric,
            roads_metric=roads_metric,
            scoring_weights=strategy.weights,
            scoring_version=strategy.scoring_version,
            road_score_decay_meters=float(internal.get("roadScoreDecayMeters", 300.0)),
            facility_label=strategy.facilityLabel,
            limitations_common=strategy.disclaimers,
            check_cancel=lambda: self._checkpoint(task_id),
        )
        ws.candidate_result = candidate_result
        warnings = _merge_warnings(state.get("warnings"), demand_grid.warnings, fallback_water_warnings, candidate_result.warnings)
        candidate_summary = {
            "candidateCount": len(candidate_result.candidates),
            "singlePointTopIds": [c.candidateId for c in candidate_result.candidates[:5]],
            "candidateAudit": candidate_result.audit,
            "scoring": {
                "weightsOriginal": candidate_result.weights_original,
                "weightsApplied": candidate_result.weights_applied,
                "unavailableDimensions": candidate_result.unavailable_dimensions,
                "version": candidate_result.scoringVersion,
            },
            "hardConstraints": candidate_result.hardConstraints,
        }
        demand_summary = {
            "pointCount": len(demand_grid.points),
            "spacingMeters": round(demand_grid.spacing_meters, 2),
            "basis": demand_grid.basis,
            "basisLabel": demand_grid.basis_label,
            "anchorCount": demand_grid.anchor_count,
            "totalWeight": demand_grid.total_weight,
            "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
            "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
            "isProxy": True,
            "notPopulation": True,
        }
        self.publisher.publish(
            task_id,
            "candidates_generated",
            {
                "candidateCount": len(candidate_result.candidates),
                "candidateAudit": candidate_result.audit,
                "singlePointTopIds": [c.candidateId for c in candidate_result.candidates[:5]],
                "demandGrid": demand_summary,
                "scoring": candidate_summary["scoring"],
                "candidateLimit": int(internal.get("maxCandidates", 80)),
                "note": "candidates_generated 仅表示单点评分候选已生成；推荐组合在 optimization_completed 中给出",
            },
        )
        return {
            "candidates_summary": {**candidate_summary, "demandGrid": demand_summary},
            "warnings": warnings,
        }

    def run_optimization(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "OPTIMIZING")
        ws = self._ws(task_id)
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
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

        solution = solve_for(k)
        self._checkpoint(task_id)
        ws.optimization = solution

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
            selection_method = "MCLP_CP_SAT"
        elif solution.status == "NO_UNMET_DEMAND":
            selection_method = "NONE_NO_UNMET_DEMAND"
        elif not cands:
            selection_method = "NONE_NO_CANDIDATES"
        else:
            selection_method = "SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED"

        # 阶段 22：对选定解（及现状基线）计算真实 OSM 道路最短路径口径的网络覆盖
        candidate_xy = np.asarray([(c.x, c.y) for c in cands_by_index], dtype=float) if cands_by_index else np.empty((0, 2), dtype=float)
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
            data_mode=str(state.get("effective_data_mode") or "REAL"),
        )

        # What-if：同一数据快照、候选集、需求代理权重与算法版本下比较不同设施数量
        scenarios: list[dict[str, Any]] = []
        if cands_by_index:
            requested_counts = {int(c) for c in (strategy.internal.get("whatIfCounts") or []) if int(c) > 0}
            requested_counts.add(k)
            for count in sorted(requested_counts):
                sol = solution if count == k else solve_for(count)
                self._checkpoint(task_id)
                if sol.has_solution:
                    scenario_ids = [by_index[j].candidateId for j in sol.selected_indices if j in by_index]
                    new_weight = float(sol.objective_weight)
                    after_ratio = (candidate_result.baselineCoveredWeight + new_weight) / candidate_result.totalDemandWeight if candidate_result.totalDemandWeight > 0 else 0.0
                    scenarios.append(
                        {
                            "facilityCount": count,
                            "selectedCount": len(scenario_ids),
                            "selectedCandidateIds": scenario_ids,
                            "status": sol.status,
                            "hasSolution": True,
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
                            "assumption": "同一数据快照、需求代理网格、候选集、服务半径与既有覆盖基线；仅比较新增代理需求覆盖权重变化，不代表真实人口或未来收益",
                        }
                    )
                else:
                    scenarios.append(
                        {
                            "facilityCount": count,
                            "selectedCount": 0,
                            "selectedCandidateIds": [],
                            "status": sol.status,
                            "hasSolution": False,
                            "objectiveValue": 0.0,
                            "newlyCoveredWeight": 0.0,
                            "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
                            "totalDemandWeight": candidate_result.totalDemandWeight,
                            "coverageRatioBefore": round(candidate_result.baselineCoverageRatio, 6),
                            "coverageRatioAfter": None,
                            "improvement": None,
                            "solveTimeMs": round(sol.solve_time_ms, 3),
                            "gap": round(sol.gap, 6) if sol.gap is not None else None,
                            "solver": "OR-Tools CP-SAT",
                            "assumption": "同一数据快照、需求代理网格、候选集、服务半径与既有覆盖基线；未获得可行解，不能给出覆盖变化结论",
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
        count_item = state["parameters"].get("newFacilityCount") or {}
        requested_count = int(count_item.get("effectiveValue", k) or 0)
        count_source = str(count_item.get("source") or "UNKNOWN")
        suggested_count, suggested_basis, suggested_rationale = reconcile_suggested_facility_count(
            requested_count=requested_count,
            count_source=count_source,
            area_coverage_ratio=float(coverage.area_coverage_ratio or 0.0),
            demand_coverage_ratio=float(candidate_result.baselineCoverageRatio or 0.0),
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
        candidate_payload = {
            "taskId": task_id,
            "coordinateSystem": "WGS84",
            "coordinateSemantic": "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）",
            "items": [c.api_item() for c in cands],
            "candidateCount": len(cands),
            "suggestedFacilityCount": suggested_count,
            "suggestedFacilityCountSource": suggested_basis,
            "suggestedFacilityCountRationale": suggested_rationale,
            "selectedFacilityCount": len(selected_ids),
            "candidateAudit": candidate_audit,
            "selectionMethod": selection_method,
            "algorithmName": MCLP_NAME,
            "algorithmVersion": MCLP_VERSION,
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
        if solution.status == "FEASIBLE":
            warnings.append(f"MCLP 在 {time_limit:g} 秒时间限制内仅找到可行解（gap={solution.gap}），未证明最优")
        elif solution.status == "NO_UNMET_DEMAND":
            warnings.append(
                "MCLP 状态 NO_UNMET_DEMAND：现状面积与需求代理覆盖已充分，没有尚未被既有药店覆盖的正权重需求，新增覆盖增益为0；未产生推荐候选点。"
            )
            if suggested_count == 0 and count_source == "AUTO_ESTIMATED":
                warnings.append(f"自动建议新增数量已按实际覆盖结果调整为0：{suggested_rationale}")
        elif not solution.has_solution:
            warnings.append(f"MCLP 未获得可行解（状态 {solution.status}）：候选点列表仅代表单点评分排序，不代表组合最优，不可直接作为推荐方案")
        if len(cands_by_index) < k and cands_by_index:
            warnings.append(f"满足硬约束的候选点仅 {len(cands_by_index)} 个，少于请求新增设施数量 {k}")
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

    def build_evidence(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "BUILDING_EVIDENCE")
        ws = self._ws(task_id)
        strategy = self.applications.get(state.get("application_type", "PHARMACY"))
        coverage_metrics = ws.coverage.metrics() if ws.coverage else {}
        candidate_result = ws.candidate_result
        solution = ws.optimization
        demand_grid = ws.demand_grid
        environment = ws.environment or {}
        effective_mode = state.get("effective_data_mode", "REAL")
        requested_mode = state.get("requested_data_mode", "REAL")
        outcome = ws.acquisition
        region = ws.region
        region_meta = region.api_dump()
        region_meta.pop("geometry", None)

        datasets_meta = [ds.metadata() for ds in ws.datasets.values()]
        provenance_items: list[dict[str, Any]] = []
        for dataset_key, dataset in ws.datasets.items():
            provenance_items.append(
                {
                    "dataset": dataset_key,
                    "datasetId": dataset.dataset_id,
                    "datasetType": dataset.dataset_type,
                    "provider": dataset.provider,
                    "dataMode": dataset.data_mode,
                    "qualityStatus": dataset.quality_status,
                    **provenance_from_meta(dataset.meta, default_source=dataset.provider),
                    "warnings": list(dataset.warnings),
                }
            )
        source_summaries: list[str] = []
        seen_sources: set[tuple[Any, ...]] = set()
        for item in provenance_items:
            signature = (
                item.get("provider"),
                item.get("datasetType"),
                item.get("retrievalMethod"),
                item.get("fetchedAt"),
                item.get("completeness"),
                bool(item.get("approximate")),
            )
            if signature in seen_sources:
                continue
            seen_sources.add(signature)
            source_summaries.append(
                f"{item.get('provider')}/{item.get('datasetType')}：source={item.get('dataSource')}，method={item.get('retrievalMethod')}，"
                f"status={item.get('retrievalStatus')}，fetchedAt={item.get('fetchedAt') or '未记录'}，"
                f"completeness={item.get('completeness')}，approximate={bool(item.get('approximate'))}"
            )
        temporal_note = (
            "数据来源/获取时间/完整性取自各数据集 provenance：" + "；".join(source_summaries) + "。未进行外部独立时效性验证。"
            if provenance_items
            else "无数据集 provenance 可披露；未进行外部独立时效性验证。"
        )
        warnings = _merge_warnings(
            state.get("warnings"),
            [w for ds in ws.datasets.values() for w in ds.warnings],
            environment.get("warnings"),
        )
        network_access = ws.network_access or {}
        network_available = bool(network_access.get("available"))
        network_check = {
            "name": "networkCoverage",
            "status": "AVAILABLE_AUXILIARY" if network_available else "NOT_AVAILABLE",
            "note": (
                f"真实 OSM 路网最短路径可达性已作为辅助指标计算（阈值 {network_access.get('thresholdMeters')} 米，"
                "非步行时间/非主优化口径）；主覆盖指标仍是欧氏距离缓冲区覆盖率。"
                if network_available
                else "网络最短路径可达性不可用（无可用路网或吸附失败）；主覆盖指标为欧氏距离缓冲区覆盖率，不代表真实道路可达性。"
            ),
        }
        overall = "GOOD"
        if effective_mode == "MOCK":
            overall = "DEGRADED"
        if any(ds.quality_status != "GOOD" for ds in ws.datasets.values()):
            overall = "DEGRADED"
        quality_report = {
            "overallStatus": overall,
            "isMock": effective_mode == "MOCK",
            "requestedDataMode": requested_mode,
            "effectiveDataMode": effective_mode,
            "fallback": outcome.fallback if outcome else None,
            "dataModeDisclosure": (
                "本次结果显式使用 MOCK 模拟数据，仅用于演示，不代表任何真实地理事实或真实人口分布" if effective_mode == "MOCK" else "本次结果使用 REAL 真实数据源；获取失败不会静默切换 MOCK"
            ),
            "datasets": datasets_meta,
            "provenance": provenance_items,
            "checks": [
                {
                    "name": "coordinateNormalization",
                    "status": "PASSED",
                    "note": "内部统一 WGS84；GCJ-02 数据逐点专用偏移转换，WGS84 数据不重复偏移",
                },
                {
                    "name": "geometryValidity",
                    "status": "REPAIRED" if (region and region.repairOperations) else "PASSED",
                    "repairs": region.repairOperations if region else [],
                },
                {
                    "name": "regionClipping",
                    "status": "PASSED",
                    "note": "POI 按区域 covers 过滤；道路/水系/桥梁按区域 intersection 裁剪",
                },
                {"name": "dataCompleteness", "status": overall, "note": "各数据集要素数与质量状态见 datasets"},
                {
                    "name": "dataModeDisclosure",
                    "status": effective_mode,
                    "fallbackApplied": bool(outcome and outcome.fallback),
                },
                {
                    "name": "networkDiagnostics",
                    "status": (environment.get("network") or {}).get("status", "NOT_AVAILABLE"),
                },
                network_check,
                {
                    "name": "populationData",
                    "status": "NOT_AVAILABLE",
                    "note": "无可靠人口栅格/统计数据，需求为代理估计",
                },
                {
                    "name": "landUseData",
                    "status": "NOT_AVAILABLE",
                    "note": "无土地用途/产权/规划审批/禁建区数据，候选点不等于可建设地块",
                },
                {
                    "name": "temporalFreshness",
                    "status": "UNKNOWN",
                    "note": temporal_note,
                },
            ],
            "warnings": warnings,
        }

        coverage_only = state.get("parameters", {}).get("newFacilityCount", {}).get("effectiveValue") == 0
        limitations: list[str] = []
        for item in strategy.disclaimers:
            if item not in limitations:
                limitations.append(item)
        extras = [
            f"主覆盖与 MCLP 采用欧氏距离（{coverage_metrics.get('thresholdMeters')} 米）缓冲口径，不代表步行/驾车时间或实际消费行为；"
            "真实 OSM 道路最短路径可达性作为辅助指标单独披露于 metrics.networkAccessibility，不替换主解。",
            environment.get("bridgeEvidenceNote", ""),
            environment.get("networkCoverageNote", ""),
            "需求代理网格不是人口数据；面积覆盖率与需求加权（代理）覆盖率分母不同，不得混用。",
        ]
        if effective_mode == "MOCK":
            extras.append("数据模式为 MOCK：所有空间数据由程序模拟生成，仅用于功能演示，不能用于任何现实决策。")
        roads_dataset = ws.datasets.get("roads")
        if roads_dataset is None or roads_dataset.feature_count == 0:
            road_provenance = provenance_from_meta(roads_dataset.meta if roads_dataset is not None else {}, default_source="OSM")
            extras.append(
                f"道路数据缺失（OSM 实时来源 {road_provenance.get('retrievalMethod') or 'UNKNOWN'}，"
                f"状态 {road_provenance.get('retrievalStatus') or 'UNKNOWN'}）："
                f"{road_provenance.get('degradationReason') or '实时 OSM 数据源未返回可用道路/可能无法覆盖该区域'}。"
                "本次未计算道路密度、路网连通性与道路可达性评分；覆盖与候选评分仅基于真实药店 POI、需求代理与欧氏距离，未使用 MOCK 数据替代。"
            )
        water_dataset = ws.datasets.get("waterways")
        water_meta = (water_dataset.meta if water_dataset is not None else {}) or {}
        water_completeness = str(water_meta.get("waterCompleteness") or ("UNAVAILABLE" if water_dataset is None else "UNKNOWN"))
        fallback_radius = float(strategy.internal.get("waterPoiFallbackRadiusMeters", 250.0))
        water_fallback_applied = bool(water_meta.get("waterFallbackApplied")) or any("公园/湖泊/水库/湿地" in str(item) for item in (state.get("warnings") or []))
        if water_dataset is None or water_dataset.feature_count == 0:
            if water_fallback_applied:
                extras.append(
                    f"OSM 水系数据缺失或为空（completeness={water_completeness}）：已用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带近似排除明显公园/湖面；"
                    "该近似不等同真实水体边界，其余河道/小水体仍可能未覆盖，推荐点必须实地踏勘核查，不能直接作为选址结论。"
                )
            else:
                extras.append(
                    f"水系数据缺失或不可用（completeness={water_completeness}）：候选点未完整执行水体排除/滨水风险筛查，可能落在湖泊、河道、公园等不可建设范围；候选点（尤其推荐点）必须实地踏勘核查，不能直接作为选址结论。"
                )
        elif water_fallback_applied or water_meta.get("approximateWaterExclusion"):
            extras.append(
                f"OSM 水系数据不完整（completeness={water_completeness}）：保留已获取的真实 OSM 水系几何，并额外用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带近似补漏；"
                "该近似不等同真实水体边界，不能作为精确湖泊边界；推荐点必须实地踏勘核查。"
            )
        elif water_completeness != "COMPLETE":
            extras.append(
                f"OSM 水系数据不完整（completeness={water_completeness}）：未获得有效近似兜底，候选点可能落入未解析的湖泊/河道/公园；必须实地踏勘核查，不能直接作为选址结论。"
            )
        if coverage_only:
            extras.append("本次仅分析现状（newFacilityCount=0）：未生成候选点，未启用单点评分与 MCLP 组合优化，不提供选址推荐。")
        elif solution is not None and not solution.has_solution:
            if solution.status == "NO_UNMET_DEMAND":
                extras.append(
                    f"组合优化状态为 NO_UNMET_DEMAND（{solution.message}）：现状覆盖充分，无新增需求；"
                    "未生成候选点，不提供新增选址推荐，不可将面积配额初始估算当作已验证建设需求。"
                )
            else:
                extras.append(f"组合优化状态为 {solution.status}（{solution.message}）：候选点只按单点评分排序，不得称为组合最优或直接作为推荐方案。")
        if ws.scenarios:
            extras.append("What-if 为同一数据快照与模型假设下的确定性对比，不是对未来真实结果的保证。")
        network_access = ws.network_access or {}
        if network_access:
            if network_access.get("available"):
                extras.append(
                    "网络可达性=基于 OSM 道路几何构网的最短路径长度（米）与需求代理权重口径；"
                    "未建模道路等级限速、单行、拥堵、步行时间，且只覆盖可吸附到道路节点的需求点；不替换欧氏 MCLP 主解。"
                )
                for item in network_access.get("warnings") or []:
                    extras.append(str(item))
            else:
                extras.append("网络可达性辅助指标不可用：" + "；".join(str(w) for w in (network_access.get("warnings") or [])))
        for item in extras:
            if item and item not in limitations:
                limitations.append(item)

        if demand_grid is None or ws.candidate_payload is None:
            raise AppError("SPATIAL_ANALYSIS_FAILED", "证据构建缺少需求网格或候选/优化结果", status_code=500)
        if not coverage_only and (candidate_result is None or solution is None):
            raise AppError("SPATIAL_ANALYSIS_FAILED", "证据构建缺少候选或优化结果", status_code=500)

        algorithms = [
            {
                "role": "覆盖分析",
                "name": COVERAGE_ALGORITHM,
                "version": COVERAGE_VERSION,
                "config": {
                    "thresholdMeters": coverage_metrics.get("thresholdMeters"),
                    "bufferResolution": strategy.internal.get("bufferResolution", 16),
                    "metricCrs": coverage_metrics.get("metricCrs"),
                    "distanceType": "EUCLIDEAN",
                },
            },
            {
                "role": "需求代理网格",
                "name": "ADAPTIVE_GRID_PROXY",
                "version": "1.0.0",
                "config": {
                    "spacingMeters": round(demand_grid.spacing_meters, 2),
                    "maxPoints": strategy.internal.get("maxDemandPoints"),
                    "basis": demand_grid.basis,
                    "anchorCount": demand_grid.anchor_count,
                    "weightFloor": strategy.internal.get("demandWeightFloor"),
                    "maxDemandPoints": strategy.internal.get("maxDemandPoints"),
                },
            },
        ]
        if not coverage_only and candidate_result is not None:
            algorithms.extend(
                [
                    {
                        "role": "候选点单点评分",
                        "name": "SINGLE_POINT_WEIGHTED_SCORE",
                        "version": candidate_result.scoringVersion,
                        "config": {
                            "weightsOriginal": candidate_result.weights_original,
                            "weightsApplied": candidate_result.weights_applied,
                            "unavailableDimensions": candidate_result.unavailable_dimensions,
                            "hardConstraints": candidate_result.hardConstraints,
                        },
                    },
                    {
                        "role": "组合优化",
                        "name": MCLP_NAME,
                        "version": MCLP_VERSION,
                        "config": {
                            "k": state["parameters"]["newFacilityCount"]["effectiveValue"],
                            "timeLimitSeconds": self.settings.mclp_time_limit_seconds,
                            "numSearchWorkers": 1,
                            "objective": "maximize sum_i w_i y_i",
                        },
                    },
                ]
            )
        algorithms.extend(
            [
                {
                    "role": "环境诊断",
                    "name": "ENVIRONMENT_SUMMARY",
                    "version": "1.0.0",
                    "config": {"networkType": "walking", "networkCoverageEnabled": False},
                },
                {
                    "role": "报告模板",
                    "name": "EVIDENCE_TEMPLATE",
                    "version": TEMPLATE_VERSION,
                    "config": {"deterministic": True},
                },
            ]
        )
        if coverage_only:
            optimization_payload = {
                "status": "SKIPPED_COVERAGE_ONLY",
                "hasSolution": False,
                "selectionMethod": ws.selection_method,
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "objectiveValue": 0.0,
                "gap": None,
                "solveTimeMs": 0.0,
                "whatIfCount": 0,
                "coverageOnly": True,
                "message": ws.candidate_payload.get("optimizationMessage", "仅分析现状，未启用选址优化"),
            }
        else:
            optimization_payload = {
                **solution.summary(),  # type: ignore[union-attr]
                "selectionMethod": ws.selection_method,
                "selectedCandidateIds": list(ws.candidate_payload["selectedCandidateIds"]),
                "selectedCount": len(ws.candidate_payload["selectedCandidateIds"]),
            }
        metrics_payload = {
            "coverage": coverage_metrics,
            "demandProxy": ws.candidate_payload["demandGrid"],
            "optimization": optimization_payload,
            "whatIf": ws.scenarios,
            "networkAccessibility": ws.network_access or {"available": False, "status": "NOT_AVAILABLE"},
            "facilityCounts": {
                "suggestedFacilityCount": ws.candidate_payload.get("suggestedFacilityCount", 0),
                "candidateCount": int(ws.candidate_payload.get("candidateCount", 0) or 0),
                "selectedFacilityCount": int(ws.candidate_payload.get("selectedFacilityCount", 0) or 0),
                "requestedFacilityCount": int(ws.candidate_payload.get("requestedFacilityCount", 0) or 0),
            },
        }
        top_candidates = (
            [
                {
                    "candidateId": c.candidateId,
                    "rank": c.rank,
                    "score": c.score,
                    "selectedByOptimization": c.selectedByOptimization,
                    "estimatedNewDemandWeight": round(c.estimatedNewDemandWeight, 6),
                    "reasons": list(c.reasons[:3]),
                    "limitations": list(c.limitations[:2]),
                }
                for c in candidate_result.candidates[:5]
            ]
            if candidate_result is not None
            else []
        )
        data_mode_payload = {
            "requestedDataMode": requested_mode,
            "effectiveDataMode": effective_mode,
            "fallback": outcome.fallback if outcome else None,
            "disclosure": quality_report["dataModeDisclosure"],
        }
        evidence: dict[str, Any] = {
            "taskId": task_id,
            "applicationType": strategy.applicationType,
            "displayName": strategy.displayName,
            "region": region_meta,
            "parameters": state.get("parameters", {}),
            "parameterCatalog": strategy.parameter_schema(),
            "dataMode": data_mode_payload,
            "metrics": metrics_payload,
            "environment": environment,
            "quality": quality_report,
            "datasets": datasets_meta,
            "algorithms": algorithms,
            "limitations": limitations,
            "selectedCandidateIds": ws.candidate_payload["selectedCandidateIds"],
            "suggestedFacilityCount": int(ws.candidate_payload.get("suggestedFacilityCount", 0) or 0),
            "suggestedFacilityCountSource": ws.candidate_payload.get("suggestedFacilityCountSource"),
            "suggestedFacilityCountRationale": ws.candidate_payload.get("suggestedFacilityCountRationale"),
            "candidateCount": int(ws.candidate_payload.get("candidateCount", 0) or 0),
            "selectedFacilityCount": int(ws.candidate_payload.get("selectedFacilityCount", 0) or 0),
            "candidateAudit": ws.candidate_payload.get("candidateAudit") or {},
            "topCandidates": top_candidates,
            "scoring": ws.candidate_payload["scoring"],
            "coverageOnly": coverage_only,
            "coverageMetrics": coverage_metrics,
        }
        ws.evidence = evidence
        self.store.update_task(task_id, lambda t: setattr(t, "warnings", list(warnings)))
        return {
            "evidence": evidence,
            "quality_report": quality_report,
            "limitations": limitations,
            "warnings": warnings,
        }





__all__ = ["WorkflowNodes"]
