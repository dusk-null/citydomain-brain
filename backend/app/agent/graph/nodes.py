"""LangGraph 工作流节点实现。

每个节点：进入时记录 currentStage 并检查协作式取消标志；只调用注册能力对应的
Application/Domain 服务；返回可序列化的部分 State 更新；重对象保存在 workspace。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from shapely.geometry import shape
from shapely.ops import unary_union

from app.agent.graph.candidate_nodes import CandidateNodesMixin
from app.agent.graph.evidence_nodes import EvidenceNodesMixin
from app.agent.graph.finalization_nodes import FinalizationNodesMixin
from app.agent.graph.helpers import (
    _baseline_demand_stats as _baseline_demand_stats,
)
from app.agent.graph.helpers import (
    _dataset_points as _dataset_points,
)
from app.agent.graph.helpers import (
    _merge_warnings as _merge_warnings,
)
from app.agent.graph.helpers import (
    _needs_water_fallback as _needs_water_fallback,
)
from app.agent.graph.helpers import (
    _to_metric_points as _to_metric_points,
)
from app.agent.graph.helpers import (
    _union_metric as _union_metric,
)
from app.agent.graph.llm_orchestrator import (
    PIPELINE_ORDER as ORCHESTRATION_PIPELINE_ORDER,
)
from app.agent.graph.llm_orchestrator import (
    TaskOrchestrator,
    allowed_next_nodes,
    append_decision,
    build_decision_revision,
    deterministic_next_node,
    now_iso,
)
from app.agent.graph.network_nodes import NetworkNodesMixin
from app.agent.graph.optimization_nodes import OptimizationNodesMixin
from app.agent.graph.orchestrator import build_task_plan, record_revision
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
from app.domain.task import ClarificationFieldModel, ClarificationState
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
from app.spatial.optimization.mclp import (
    ALGORITHM_NAME as MCLP_NAME,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_VERSION as MCLP_VERSION,
)

logger = logging.getLogger(__name__)

class WorkflowNodes(NetworkNodesMixin, CandidateNodesMixin, OptimizationNodesMixin, EvidenceNodesMixin, FinalizationNodesMixin):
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
        self.task_orchestrator = TaskOrchestrator(self.settings)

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
        requested_type = state.get("application_type") or self.applications.default_type()
        parse_result = self.request_parsing.parse(state.get("user_prompt", ""), requested_type)
        parsed = parse_result.parsed
        # 审计：与 ConversationNodes/AgentParseService 共用同一解析审计结构
        self.store.append_audit(task_id, {"stage": "parse_intent", "kind": "llm_parse", **parse_result.llm_audit})
        if not parse_result.supported:
            raise AppError(
                "UNSUPPORTED_APPLICATION",
                parse_result.unsupported_reason
                or parsed.unsupportedReason
                or f"当前版本仅支持{self.applications.supported_summary()}场景",
                {"applicationType": "UNSUPPORTED", "requestedApplicationType": state.get("application_type")},
                status_code=422,
            )
        warnings = list(state.get("warnings", []))
        if parse_result.parse_warning:
            warnings.append(parse_result.parse_warning)
        parsed_intent = {
            "applicationType": requested_type,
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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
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

    def orchestrate_plan(self, state: AnalysisState) -> dict[str, Any]:
        """任务内部 GIS 节点动态编排：生成 task_plan，后续节点按计划条件路由（k=0 跳过组合优化）。"""
        task_id = state["task_id"]
        self._enter(task_id, "ORCHESTRATING_TASK")
        ws = self._ws(task_id)
        plan = build_task_plan(
            dict(state),
            facility_label=self.applications.get(
                state.get("application_type") or self.applications.default_type()
            ).facilityLabel,
        )
        ws.task_plan = plan
        self.publisher.publish(
            task_id,
            "task_plan_created",
            {
                "planVersion": plan["version"],
                "coverageOnly": plan["coverageOnly"],
                "optimizationMode": plan["optimizationMode"],
                "steps": [
                    {"step": step["step"], "node": step["node"], "mode": step["mode"], "reason": step["reason"]}
                    for step in plan["steps"]
                ],
                "dataSources": plan["dataSources"],
                "layerPlan": plan["layerPlan"],
                "revision": plan["revision"],
            },
        )
        # 计划本体写入 state/workspace、SSE task_plan_created 事件与 result.taskPlan；
        # 不写入 LLM/skill audit log，保持 audit 记录 llm_parse + skill_call + explanation/validation 的既有契约。
        return {"task_plan": plan, "last_executed_node": "orchestrate_plan"}

    # ------------------------------------------------- LLM 任务内节点级编排
    @staticmethod
    def _orchestration_observations(ws: TaskWorkspace, state: AnalysisState) -> dict[str, Any]:
        observations: dict[str, Any] = {}
        region = ws.region
        if region is not None:
            area = float(getattr(region, "areaSquareMeters", 0) or 0)
            observations["region"] = {
                "name": region.name or region.formattedAddress,
                "areaKm2": round(area / 1_000_000.0, 2) if area else None,
                "radiusMeters": getattr(region, "radiusMeters", None),
            }
        datasets = ws.datasets or {}
        pharmacies = datasets.get("pharmacies")
        if pharmacies is not None:
            observations["facilityCount"] = int(pharmacies.feature_count)
        coverage_metrics = state.get("coverage_metrics")
        if isinstance(coverage_metrics, dict) and coverage_metrics:
            observations["coverage"] = {
                key: coverage_metrics.get(key)
                for key in ("areaCoverageRatio", "thresholdMeters", "facilityCount")
                if key in coverage_metrics
            }
        candidates_summary = state.get("candidates_summary")
        if isinstance(candidates_summary, dict) and candidates_summary:
            observations["candidates"] = {
                key: candidates_summary.get(key)
                for key in ("candidateCount", "skipped", "coverageOnly")
                if key in candidates_summary
            }
        optimization_summary = state.get("optimization_summary")
        if isinstance(optimization_summary, dict) and optimization_summary:
            observations["optimization"] = {
                key: optimization_summary.get(key)
                for key in ("status", "selectedCount", "skipped")
                if key in optimization_summary
            }
        warnings = [str(item)[:160] for item in (state.get("warnings") or []) if item]
        if warnings:
            observations["warningsPreview"] = warnings[:3]
        return observations

    def _record_retry_decision(
        self,
        state: dict[str, Any],
        *,
        node_name: str,
        exc: AppError,
        decision: dict[str, Any],
        hints: dict[str, Any],
    ) -> dict[str, Any]:
        task_id = state.get("task_id")
        ws = self._ws(task_id) if task_id else None
        plan = state.get("task_plan") if isinstance(state.get("task_plan"), dict) else None
        if not isinstance(plan, dict) and ws is not None and isinstance(getattr(ws, "task_plan", None), dict):
            plan = ws.task_plan
        if not isinstance(plan, dict):
            plan = {"orchestration": {"decisions": []}}
        previous_pref = str(hints.get("poiSourcePreference") or "AUTO").upper()
        next_pref = str(decision.get("sourcePreference") or "AUTO").upper()
        entry: dict[str, Any] = {
            "at": now_iso(),
            "afterNode": node_name,
            "action": decision.get("action"),
            "nextNode": node_name,
            "source": decision.get("source"),
            "reason": decision.get("reason"),
            "sourcePreference": next_pref,
            "fromSource": previous_pref,
            "toSource": next_pref if next_pref != "AUTO" else None,
            "errorCode": exc.code,
            "errorMessage": str(exc.message)[:240],
            "promptVersion": decision.get("promptVersion"),
            "model": decision.get("model"),
            "fallbackReason": decision.get("fallbackReason"),
        }
        if decision.get("tokenUsage"):
            entry["tokenUsage"] = decision["tokenUsage"]
        append_decision(plan, entry)
        if decision.get("action") == "retry":
            revision = record_revision(
                plan,
                node=node_name,
                kind="NODE_RETRY",
                reason=str(decision.get("reason") or f"{node_name} 失败后切换数据源重试").strip(),
                decidedBy=str(decision.get("source") or "DETERMINISTIC"),
                fromSource=previous_pref,
                toSource=next_pref,
                errorCode=exc.code,
                errorMessage=str(exc.message)[:240],
                orchestrationVersion=str(decision.get("promptVersion") or ""),
            )
            if ws is not None:
                ws.task_plan = plan
            if task_id:
                self.publisher.publish(task_id, "task_plan_revised", {"revision": revision, "taskPlan": plan})
        elif task_id and decision.get("source") == "LLM":
            self.publisher.publish(task_id, "task_plan_revised", {"revision": None, "taskPlan": plan})
        return plan

    def wrap_retryable_node(
        self,
        node_name: str,
        fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """节点失败时询问 LLM 编排器是否切换数据源重试；LLM 不可用/决定失败则原样抛出。"""

        def wrapped(state: dict[str, Any]) -> dict[str, Any]:
            max_retries = max(0, int(getattr(self.settings, "agent_task_orchestration_max_retries", 1)))
            attempts = 0
            hints = dict(state.get("orchestration_hints") or {})
            local_state: dict[str, Any] = dict(state)
            local_state["orchestration_hints"] = hints
            while True:
                try:
                    update = fn(local_state)
                    break
                except AppError as exc:
                    if attempts >= max_retries or not self.task_orchestrator.available:
                        raise
                    decision = self.task_orchestrator.decide_after_failure(
                        node=node_name,
                        error_code=exc.code,
                        error_message=exc.message,
                        attempt=attempts + 1,
                        max_retries=max_retries,
                        current_source_preference=str(hints.get("poiSourcePreference") or "AUTO"),
                        state=local_state,
                    )
                    plan = self._record_retry_decision(local_state, node_name=node_name, exc=exc, decision=decision, hints=hints)
                    local_state["task_plan"] = plan
                    if decision.get("action") != "retry":
                        raise
                    attempts += 1
                    preference = str(decision.get("sourcePreference") or "OSM").upper()
                    previous = str(hints.get("poiSourcePreference") or "AUTO").upper()
                    if preference not in {"AMAP", "OSM"} or preference == previous:
                        raise
                    hints["poiSourcePreference"] = preference
                    local_state = dict(local_state)
                    local_state["orchestration_hints"] = hints
            if not isinstance(update, dict):
                update = {}
            update = dict(update)
            update["last_executed_node"] = node_name
            if hints:
                update["orchestration_hints"] = hints
            if isinstance(local_state.get("task_plan"), dict):
                update["task_plan"] = local_state["task_plan"]
            return update

        wrapped.__name__ = getattr(fn, "__name__", node_name)
        return wrapped

    def orchestrate_next(self, state: AnalysisState) -> dict[str, Any]:
        """任务内节点级自主编排：每完成一个节点后决定下一步（保持 DAG 前驱约束与安全跳过规则）。"""
        task_id = state["task_id"]
        self._checkpoint(task_id)
        ws = self._ws(task_id)
        last = str(state.get("last_executed_node") or "orchestrate_plan")
        if last == "persist_result":
            return {"orchestration_next": "END"}
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        plan = state.get("task_plan") if isinstance(state.get("task_plan"), dict) else None
        if not isinstance(plan, dict) and isinstance(getattr(ws, "task_plan", None), dict):
            plan = ws.task_plan
        if not isinstance(plan, dict):
            plan = build_task_plan(dict(state), facility_label=strategy.facilityLabel)

        completed_nodes = [str(node) for node in (state.get("completed_nodes") or [])]
        if last in ORCHESTRATION_PIPELINE_ORDER and last not in completed_nodes:
            completed_nodes.append(last)
        elif last == "orchestrate_plan" and last not in completed_nodes:
            completed_nodes.append(last)

        allowed = allowed_next_nodes(last, dict(state), completed_nodes)
        deterministic = deterministic_next_node(last, dict(state))
        if not allowed:
            # 没有合法后继：若流程已完成则结束；否则暴露内部错误，不伪造成功
            if last == "persist_result" or state.get("summary") is not None:
                return {"task_plan": plan, "orchestration_next": "END", "completed_nodes": completed_nodes}
            raise AppError("TASK_ORCHESTRATION_FAILED", f"节点 {last} 之后不存在合法后继节点", {"node": last, "completedNodes": completed_nodes}, status_code=500)
        if deterministic not in allowed:
            deterministic = allowed[0]
        observations = self._orchestration_observations(ws, state)
        decision = self.task_orchestrator.decide_next(
            current_node=last,
            allowed_next=allowed,
            deterministic_next=deterministic,
            state=dict(state),
            observations=observations,
            facility_label=strategy.facilityLabel,
        )
        next_node = str(decision.get("nextNode") or deterministic)
        if next_node not in allowed:
            decision["fallbackReason"] = f"INVALID_NEXT_NODE:{next_node}"
            decision["source"] = "DETERMINISTIC"
            decision["action"] = "next"
            next_node = deterministic
        hints = dict(state.get("orchestration_hints") or {})
        preference = str(decision.get("sourcePreference") or "AUTO").upper()
        data_mode = str(state.get("requested_data_mode") or "REAL").upper()
        if last == "orchestrate_plan" and data_mode != "MOCK":
            if preference in {"AMAP", "OSM"}:
                hints["poiSourcePreference"] = preference
                data_sources = plan.setdefault("dataSources", {})
                data_sources["sourcePreference"] = preference
                data_sources["effectivePreference"] = "OSM_OVERPASS" if preference == "OSM" else "AMAP_ONLY"
            elif preference == "AUTO":
                hints.pop("poiSourcePreference", None)
        else:
            preference = "AUTO"
        entry: dict[str, Any] = {
            "at": now_iso(),
            "afterNode": last,
            "action": decision.get("action") or "next",
            "nextNode": next_node,
            "deterministicNext": deterministic,
            "allowedNext": allowed,
            "source": decision.get("source"),
            "reason": decision.get("reason"),
            "sourcePreference": preference,
            "promptVersion": decision.get("promptVersion"),
            "model": decision.get("model"),
            "fallbackReason": decision.get("fallbackReason"),
            "elapsedMs": decision.get("elapsedMs"),
        }
        if decision.get("tokenUsage"):
            entry["tokenUsage"] = decision["tokenUsage"]
        append_decision(plan, entry)
        revision = build_decision_revision(
            plan,
            node=last,
            decision={**decision, "nextNode": next_node, "sourcePreference": preference},
            deterministic_next=deterministic,
            allowed_next=allowed,
        )
        if revision is not None:
            skipped = revision.get("skippedNodes") if isinstance(revision.get("skippedNodes"), list) else []
            if skipped:
                for step in plan.get("steps") or []:
                    if isinstance(step, dict) and step.get("node") in skipped and step.get("mode") != "SKIP":
                        step["mode"] = "SKIP"
                        step["status"] = "SKIPPED"
                        step["reason"] = f"{step.get('reason') or ''}（任务编排器跳过：{decision.get('reason') or ''}）".strip()
            ws.task_plan = plan
            self.publisher.publish(task_id, "task_plan_revised", {"revision": revision, "taskPlan": plan})
        else:
            ws.task_plan = plan
        return {
            "task_plan": plan,
            "completed_nodes": completed_nodes,
            "orchestration_next": next_node,
            "orchestration_hints": hints,
        }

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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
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
        preference = str((state.get("orchestration_hints") or {}).get("poiSourcePreference") or "").upper()
        if preference in {"AMAP", "OSM"}:
            # 任务编排器选择的数据源偏好：只在明确指定时传入，保持旧调用方/测试替身的 3 参数签名兼容
            outcome = self.map_data.acquire(region, requested, strategy, prefer_poi_source=preference)
        else:
            outcome = self.map_data.acquire(region, requested, strategy)
        self._checkpoint(task_id)
        # 任务内动态编排修订：数据源切换（如高德 POI 无结果 → OSM Overpass 备用真实源）写入计划并披露
        task_plan = state.get("task_plan")
        if (
            isinstance(task_plan, dict)
            and isinstance(outcome.fallback, dict)
            and outcome.fallback.get("kind") == "DATA_SOURCE_SWITCH"
        ):
            revision = record_revision(
                task_plan,
                node="normalize_spatial_data",
                kind="DATA_SOURCE_SWITCH",
                reason=str(outcome.fallback.get("reason") or "主数据源无结果，切换到备用真实数据源"),
                fromSource=outcome.fallback.get("from"),
                toSource=outcome.fallback.get("to"),
                featureCount=outcome.fallback.get("featureCount"),
                semantics=outcome.fallback.get("semantics"),
            )
            ws.task_plan = task_plan
            self.publisher.publish(task_id, "task_plan_revised", {"revision": revision, "taskPlan": task_plan})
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
                "dataSourceSwitch": outcome.fallback if isinstance(outcome.fallback, dict) and outcome.fallback.get("kind") == "DATA_SOURCE_SWITCH" else None,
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
        if pharmacies is None:
            from app.application.actionable_diagnostics import diagnose_missing_facilities, missing_facility_failure_details

            diagnosis = diagnose_missing_facilities(
                self.map_data,
                region,
                facility_label=strategy.facilityLabel,
                keywords=tuple(strategy.diagnostic_keywords),
            )
            raise AppError(
                "DATA_INSUFFICIENT",
                f"按分析区域裁剪后未匹配到任何{strategy.facilityLabel} POI，无法进行覆盖分析；未使用模拟数据替代"
                + diagnosis["messageSuffix"],
                missing_facility_failure_details(
                    diagnosis["actionable"],
                    {"datasetId": pharmacies.dataset_id if pharmacies else None, "regionId": region.regionId},
                ),
                status_code=422,
            )
        if pharmacies.feature_count == 0:
            # Zero existing facilities is a real observation in underserved areas and a
            # legitimate starting point for site selection: baseline coverage=0, all
            # demand is unmet, candidates come from the uncovered region/road network.
            warnings = _merge_warnings(
                warnings,
                [
                    f"分析区域内真实检索到 0 家既有{strategy.facilityLabel}：以 0 家现状基线继续，"
                    "可基于需求代理与候选点推荐新增选址；未使用模拟数据替代"
                ],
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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        ws = self._ws(task_id)
        availability = {
            "region": ws.region is not None,
            "datasets": bool(ws.datasets),
            # Dataset presence is enough: an explicit 0-facility real dataset is a valid
            # zero baseline for coverage (0%) and for site-selection optimization.
            "pharmacies": bool(ws.datasets.get("pharmacies")),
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
                "reason": f"{strategy.facilityLabel}服务半径阈值已校验；MVP 采用明确标注的欧氏距离缓冲区覆盖，网络覆盖未启用",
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
                "config": {"networkType": "walking", "networkCoverageEnabled": True, "networkCoverageMode": "WALKING_IF_AVAILABLE_ELSE_EXPLICIT_FALLBACK"},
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
            "enabled": True,
            "mode": "WALKING_NETWORK_PRIMARY_IF_AVAILABLE_ELSE_EXPLICIT_EUCLIDEAN_FALLBACK",
            "reason": "执行时按真实 OSM 步行网络质量决定：REAL 且有可用步行边则启用边吸附路网多目标；"
            "无网络/MOCK 时显式降级为欧氏 MCLP 并披露，不静默、不伪造步行时间",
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
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        if region is None or not ws.datasets.get("pharmacies"):
            raise AppError(
                "SPATIAL_ANALYSIS_FAILED",
                f"覆盖分析缺少区域或{strategy.facilityLabel}数据",
                status_code=422,
            )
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

__all__ = ["WorkflowNodes"]
