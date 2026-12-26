"""分析工作流的结果最终化阶段：解释组织、后置校验与结果持久化（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

from typing import Any

from app.agent.common import merge_warnings as _merge_warnings
from app.agent.graph.orchestrator import arrange_layers, record_revision
from app.agent.graph.state import AnalysisState
from app.agent.post_validation import POST_VALIDATION_VERSION, validate_outputs
from app.application.layer_builder import build_layers
from app.application.report_builder import build_report_bundle
from app.core.exceptions import AppError
from app.domain.enums import DataMode
from app.domain.events import utc_now_iso


class FinalizationNodesMixin:
    def generate_explanation(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "GENERATING_EXPLANATION")
        ws = self._ws(task_id)
        if ws.evidence is None:
            raise AppError("AGENT_EXECUTION_FAILED", "解释生成缺少证据包", status_code=500)
        bundle = build_report_bundle(ws.evidence)
        # 阶段 11：解释组织改由白名单 Skill `explanation.compose`（Registry）执行；
        # 该 Skill 只调用 ExplanationGenerator.polish（同一算法/数字回查）。工具失败时回退模板，不伪造 LLM 成功。
        skill_result = self.skills.execute(
            "explanation.compose",
            {"evidence": ws.evidence, "templateSummary": bundle["summary"]},
            services=self.application,
            preconditions={},
        )
        self._audit_skill(task_id, "generate_explanation", skill_result)
        if skill_result.success and isinstance(skill_result.output, dict):
            polished = dict(skill_result.output)
        else:
            error = skill_result.error or {}
            polished = {
                "templateSummary": bundle["summary"],
                "narration": bundle["summary"],
                "llmUsed": False,
                "validation": "FALLBACK_TO_TEMPLATE",
                "warning": f"解释工具执行失败，已回退确定性模板解释（{error.get('code', 'SKILL_EXECUTION_FAILED')}）",
                "rejectedNumbers": [],
                "audit": {
                    "model": None,
                    "temperature": None,
                    "seed": None,
                    "promptVersion": None,
                    "rawOutput": None,
                    "tokenUsage": None,
                    "attempts": skill_result.attempts,
                    "validation": "FALLBACK_TO_TEMPLATE",
                    "fallbackReason": error.get("message"),
                },
            }
        # 审计：润色 LLM 调用元数据（模型名/温度/seed/Prompt 版本/原始输出/token/校验/回退原因）
        self.store.append_audit(
            task_id,
            {
                "stage": "generate_explanation",
                "kind": "llm_explanation",
                **(polished.get("audit") or {}),
            },
        )
        explanation = {
            "summary": bundle["summary"],
            "narration": polished.get("narration", bundle["summary"]),
            "llmUsed": bool(polished.get("llmUsed")),
            "validation": polished.get("validation", "TEMPLATE_ONLY"),
            "warning": polished.get("warning"),
            "rejectedNumbers": polished.get("rejectedNumbers", []),
        }
        ws.report_bundle = {"summary": bundle["summary"], "report": bundle["report"], "explanation": explanation}
        warnings = _merge_warnings(state.get("warnings"), [explanation["warning"]] if explanation["warning"] else [])
        if warnings != list(state.get("warnings", [])):
            self.store.update_task(task_id, lambda t: setattr(t, "warnings", list(warnings)))
        return {
            "summary": bundle["summary"],
            "report": bundle["report"],
            "explanation": explanation,
            "warnings": warnings,
        }

    def post_validate(self, state: AnalysisState) -> dict[str, Any]:
        """确定性后置校验：schema/参数二次校验/解释数值回查/引用ID存在性/禁用表述。

        - schema/参数二次校验失败（内部一致性错误）→ 显式抛 POST_VALIDATION_FAILED，不伪装成功；
        - 解释类校验失败 → 必须回退为确定性模板解释（llmUsed=False, validation=REJECTED_POST_VALIDATION），
          并在 warnings/审计日志记录；
        - 每次校验结果（pass/fallback/errors）追加到任务审计日志。
        """
        task_id = state["task_id"]
        self._enter(task_id, "POST_VALIDATING")
        ws = self._ws(task_id)
        evidence = state.get("evidence") or ws.evidence or {}
        report = state.get("report") or {}
        explanation = dict(state.get("explanation") or {})
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        template_summary = build_report_bundle(evidence)["summary"] if evidence else ""
        validation = validate_outputs(
            evidence=evidence,
            report=report,
            explanation=explanation,
            template_summary=template_summary,
            strategy=strategy,
        )
        essential_errors = [error for error in validation["errors"] if error.get("check") in ("schema", "parameterSpecs")]
        if essential_errors:
            self.store.append_audit(
                task_id,
                {
                    "stage": "post_validate",
                    "kind": "deterministic_validation",
                    "model": None,
                    "temperature": None,
                    "seed": None,
                    "promptVersion": f"post_validate_v{POST_VALIDATION_VERSION}",
                    "rawOutput": None,
                    "tokenUsage": None,
                    "attempts": 1,
                    "validation": validation,
                },
            )
            raise AppError(
                "POST_VALIDATION_FAILED",
                "后置校验失败：" + "；".join(str(error.get("message")) for error in essential_errors),
                {"errors": essential_errors, "checks": validation["checks"]},
                status_code=422,
            )
        warnings = list(state.get("warnings") or [])
        explanation_errors = [error for error in validation["errors"] if error.get("check") not in ("schema", "parameterSpecs")]
        if explanation_errors:
            messages = "；".join(str(error.get("message")) for error in explanation_errors)
            explanation = {
                **explanation,
                "narration": template_summary,
                "llmUsed": False,
                "validation": "REJECTED_POST_VALIDATION",
                "warning": f"后置校验未通过，已回退模板化解释：{messages}",
                "rejectedNumbers": sorted({str(number) for error in explanation_errors for number in (error.get("details", {}).get("numbers") or [])}),
            }
            validation["fallbackApplied"] = True
            validation["fallbackReason"] = messages
            warnings = _merge_warnings(warnings, [f"后置校验未通过，解释已回退为确定性模板：{messages}"])
        self.store.append_audit(
            task_id,
            {
                "stage": "post_validate",
                "kind": "deterministic_validation",
                "model": None,
                "temperature": None,
                "seed": None,
                "promptVersion": f"post_validate_v{POST_VALIDATION_VERSION}",
                "rawOutput": None,
                "tokenUsage": None,
                "attempts": 1,
                "validation": validation,
            },
        )
        return {"post_validation": validation, "explanation": explanation, "warnings": warnings}

    def persist_result(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "PERSISTING_RESULT")
        ws = self._ws(task_id)
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        effective_mode = state.get("effective_data_mode", "REAL")
        layers = build_layers(ws, effective_mode=effective_mode, facility_label=strategy.facilityLabel)
        task_plan = state.get("task_plan") if isinstance(state.get("task_plan"), dict) else ws.task_plan
        if isinstance(task_plan, dict):
            # 任务内动态编排：按实际生成的图层动态排序并记录 layerOrder / omitted
            layers = arrange_layers(task_plan, layers)
            ws.task_plan = task_plan
            layer_plan = task_plan.get("layerPlan") or {}
            revision = record_revision(
                task_plan,
                node="persist_result",
                kind="LAYER_PLAN",
                reason="按实际可用数据动态确定图层生成顺序并省略缺失数据层",
                layerOrder=list(layer_plan.get("layerOrder") or []),
                omitted=list(layer_plan.get("omitted") or []),
            )
            # 图层顺序修订记录在 task_plan.revisions + task_plan_revised 事件 + result.taskPlan，
            # 不追加到 audit log（audit 末尾保持 llm_explanation → deterministic_validation 契约）。
            self.publisher.publish(
                task_id,
                "task_plan_revised",
                {"revision": revision, "layerPlan": layer_plan, "taskPlanRevision": task_plan.get("revision")},
            )
        ws.layers = layers
        evidence = state.get("evidence") or ws.evidence
        generated_at = utc_now_iso()
        result_payload = {
            "taskId": task_id,
            "applicationType": strategy.applicationType,
            "displayName": strategy.displayName,
            "generatedAt": generated_at,
            "summary": state.get("summary"),
            "report": state.get("report"),
            "explanation": state.get("explanation"),
            "region": evidence["region"] if evidence else {},
            "parameters": state.get("parameters", {}),
            "parameterCatalog": strategy.parameter_schema(),
            "metrics": evidence["metrics"] if evidence else {},
            "environment": evidence["environment"] if evidence else {},
            "dataMode": evidence["dataMode"] if evidence else {},
            "dataQuality": state.get("quality_report", {}),
            "datasets": evidence["datasets"] if evidence else [],
            "algorithms": evidence["algorithms"] if evidence else [],
            "limitations": state.get("limitations", []),
            "scoring": evidence["scoring"] if evidence else {},
            "optimization": evidence["metrics"]["optimization"] if evidence else {},
            "whatIf": evidence["metrics"]["whatIf"] if evidence else [],
            "selectedCandidateIds": evidence["selectedCandidateIds"] if evidence else [],
            "suggestedFacilityCount": evidence.get("suggestedFacilityCount", 0) if evidence else 0,
            "suggestedFacilityCountSource": evidence.get("suggestedFacilityCountSource") if evidence else None,
            "suggestedFacilityCountRationale": evidence.get("suggestedFacilityCountRationale") if evidence else None,
            "candidateCount": evidence.get("candidateCount", 0) if evidence else 0,
            "selectedFacilityCount": evidence.get("selectedFacilityCount", 0) if evidence else 0,
            "candidateAudit": evidence.get("candidateAudit", {}) if evidence else {},
            "postValidation": state.get("post_validation") or {},
            "taskPlan": task_plan if isinstance(task_plan, dict) else None,
            "audit": {
                "entries": self.store.get_audit_log(task_id),
                "count": len(self.store.get_audit_log(task_id)),
            },
            "evidence": evidence,
        }
        ws.result_payload = result_payload
        self.store.set_result(task_id, result_payload)
        if ws.candidate_payload is not None:
            self.store.set_candidates(task_id, ws.candidate_payload)
        self.store.set_layers(task_id, layers)
        for layer in layers:
            self.publisher.publish(
                task_id,
                "layer_ready",
                {
                    "layerId": layer["layerId"],
                    "layerType": layer["layerType"],
                    "title": layer["title"],
                    "featureCount": layer["featureCount"],
                    "coordinateSystem": layer["coordinateSystem"],
                    "dataMode": layer["dataMode"],
                    "url": f"/api/v1/tasks/{task_id}/layers/{layer['layerId']}",
                },
            )
        self.store.update_task(
            task_id,
            lambda t: (
                setattr(t, "warnings", list(state.get("warnings", []))),
                setattr(t, "effectiveDataMode", DataMode(effective_mode)),
                setattr(t, "dataModeFallback", (ws.acquisition.fallback if ws.acquisition else None)),
            ),
        )
        return {}
