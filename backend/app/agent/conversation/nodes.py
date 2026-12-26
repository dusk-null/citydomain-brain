"""对话 Agent 最小 LangGraph 节点（阶段 1）。

节点编排：parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters。
本阶段不创建任务；后续阶段在 validate_parameters 之后接 check_clarification / plan_capabilities / execute_tools 等。
节点只做编排/校验/调用 Application Service + 白名单 SkillRegistry；不实现 GIS 算法。
"""

from __future__ import annotations

from typing import Any

from app.agent.common import merge_warnings as _merge_warnings
from app.agent.conversation.planner import build_analysis_tool_plan
from app.agent.conversation.region_stage import ConversationRegionResolver
from app.agent.conversation.state import AgentConversationState
from app.agent.skills.registry import SkillRegistry
from app.application.agent_budget import check_time_budget, check_token_budget
from app.application.agent_formatting import format_clarification_sentence, format_params_sentence, format_region_reply
from app.application.agent_parameter_governance import ParameterGovernanceService, validate_governed_parameters
from app.application.agent_request_parsing import RequestParsingService
from app.application.services import ApplicationServices
from app.domain.parsing import ParsedRequest, RegionIntent, extract_implicit_location_range, has_explicit_service_radius


def _radius_semantics_note(region: Any, parameters: Any, *, facility_label: str = "药店") -> str | None:
    """当 500 米/1 公里等只被用作分析范围半径、服务半径仍为默认值时，显式说明两者区别。"""
    if not isinstance(region, dict) or region.get("radiusMeters") is None:
        return None
    threshold = parameters.get("serviceThresholdMeters") if isinstance(parameters, dict) else None
    if not isinstance(threshold, dict) or threshold.get("validationStatus") != "VALID":
        return None
    if threshold.get("source") != "APPLICATION_DEFAULT":
        return None
    try:
        region_text = f"{float(region.get('radiusMeters')):g}"
    except (TypeError, ValueError):
        region_text = str(region.get("radiusMeters"))
    try:
        threshold_text = f"{float(threshold.get('effectiveValue')):g}"
    except (TypeError, ValueError):
        threshold_text = str(threshold.get("effectiveValue"))
    label = (facility_label or "药店").strip() or "药店"
    return (
        f"半径说明：分析范围半径 {region_text} 米（决定地图分析边界）；"
        f"{label}服务半径当前为行业默认值 {threshold_text} 米，如需调整请说“服务半径 {threshold_text} 米”。"
    )


class ConversationNodes:
    def __init__(
        self,
        *,
        application: ApplicationServices,
        skills: SkillRegistry,
        request_parsing_service: RequestParsingService,
        parameter_governance: ParameterGovernanceService,
    ) -> None:
        self.application = application
        self._skills = skills
        self.request_parsing = request_parsing_service
        self.parameter_governance = parameter_governance
        self.region_resolver = ConversationRegionResolver(application=application, skills=skills)

    @property
    def skills(self) -> SkillRegistry:
        return self._skills

    def _default_application_type(self) -> str:
        return self.application.applications.default_type()

    def _supported_summary(self) -> str:
        return self.application.applications.supported_summary()

    def _strategy_for(self, state: AgentConversationState) -> Any:
        app_type = str(state.get("application_type") or "").strip() or self._default_application_type()
        return self.application.applications.get(app_type)

    # ------------------------------------------------------------ parse_intent
    def parse_intent(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        # 阶段 2：确认回合（“开始分析”/“确认”/confirm=true）不调用 LLM 重新解析，直接沿用上轮草稿上下文
        if state.get("confirmation_requested"):
            return {
                "supported": True,
                "parse_source": "CONFIRMATION",
                "parse_warning": None,
                "parsed_intent": {
                    "applicationType": state.get("application_type") or self._default_application_type(),
                    "goal": "COVERAGE_ONLY",
                    "newFacilityCount": None,
                    "serviceThresholdMeters": None,
                    "regionIntent": state.get("region_intent") or {"type": "NONE"},
                    "unsupportedReason": None,
                    "confidence": 1.0,
                },
                "warnings": [],
                "skill_calls": [],
                "region_reused": False,
                "region_skill": None,
                "llm_audit": {
                    "source": "CONFIRMATION",
                    "skipped": True,
                    "model": None,
                    "temperature": None,
                    "seed": None,
                    "promptVersion": None,
                    "rawOutput": None,
                    "tokenUsage": {},
                    "attempts": 0,
                    "fallbackReason": None,
                    "validation": {"status": "SKIPPED", "errors": []},
                },
            }
        prompt = (state.get("user_message") or "").strip()
        if not prompt:
            label = self.application.applications.default().facilityLabel
            reply = f"请输入你的分析需求，例如“分析深圳市南山区{label}覆盖，推荐 3 家，服务半径 800 米”。"
            return {
                "supported": False,
                "parse_source": "RULE",
                "reply": reply,
                "ui_events": [{"type": "error_card", "data": {"code": "INVALID_REQUEST", "message": reply}}],
                "warnings": [],
                "skill_calls": [],
                "region_resolved": None,
                "region_error": None,
                "clarifications": [],
                "awaiting_clarification": False,
                "needs_region": False,
                "can_confirm": False,
            }
        draft_update = state.get("draft_update_intent")
        if isinstance(draft_update, dict) and any(
            draft_update.get(name) is not None
            for name in ("regionRadiusMeters", "serviceThresholdMeters", "newFacilityCount")
        ):
            # Context-aware deterministic draft edit: do not call a stateless LLM/rule
            # parser with only the short follow-up; the previous draft is the context.
            previous_intent = state.get("context_region_intent") or {}
            region_intent = dict(previous_intent) if isinstance(previous_intent, dict) else {"type": "NONE"}
            if draft_update.get("regionRadiusMeters") is not None:
                region_intent["radiusMeters"] = float(draft_update["regionRadiusMeters"])
            elif state.get("base_region_id"):
                # Same immutable region; resolver's NONE branch reuses the server region.
                region_intent = {"type": "NONE"}
            draft_app_type = str(state.get("application_type") or "").strip() or self._default_application_type()
            parsed_model = ParsedRequest.model_validate(
                {
                    "applicationType": draft_app_type,
                    "goal": "UNKNOWN",
                    "newFacilityCount": draft_update.get("newFacilityCount"),
                    "serviceThresholdMeters": draft_update.get("serviceThresholdMeters"),
                    "regionIntent": region_intent,
                    "unsupportedReason": None,
                    "confidence": 1.0,
                }
            )
            parsed_dump = parsed_model.model_dump(mode="json")
            warning = (
                "修改已应用到草稿；确认请求中的附带修改不会直接执行，请核对新确认卡并再次确认。"
                if draft_update.get("ignoredConfirmSuffix")
                else None
            )
            return {
                "token_usage": {},
                "llm_audit": {
                    "source": "DRAFT_UPDATE",
                    "skipped": True,
                    "model": None,
                    "temperature": None,
                    "seed": None,
                    "promptVersion": None,
                    "rawOutput": None,
                    "tokenUsage": {},
                    "attempts": 0,
                    "fallbackReason": None,
                    "fallbackUsed": False,
                    "validation": {"status": "PASSED", "errors": []},
                    "parsedOutput": parsed_dump,
                },
                "parse_source": "DRAFT_UPDATE",
                "parse_warning": warning,
                "parsed_intent": parsed_dump,
                "region_intent": parsed_dump["regionIntent"],
                "warnings": [warning] if warning else [],
                "skill_calls": [],
                "region_reused": False,
                "region_skill": None,
                "supported": True,
                "application_type": draft_app_type,
            }
        default_type = self._default_application_type()
        parse_result = self.request_parsing.parse(prompt, default_type)
        # Token 预算：LLM 返回后立即校验；超限则不采用该结果（不进入区域/参数/任务创建）
        usage = parse_result.token_usage
        check_token_budget(usage, int(getattr(self.application.settings, "agent_max_tokens_per_turn", 0)))
        check_time_budget(state)
        parsed = parse_result.parsed
        if parsed.serviceThresholdMeters is not None and not has_explicit_service_radius(prompt):
            # “某小区1km的药店” is an analysis-range buffer, not a pharmacy service
            # threshold. Only an explicit 服务半径/覆盖半径/半径/阈值 wording may set it.
            parsed = parsed.model_copy(update={"serviceThresholdMeters": None})
        implicit_range = extract_implicit_location_range(prompt)
        if implicit_range is not None and parsed.regionIntent.type in ("NONE", "USER_LOCATION"):
            # A bare “1km以内” analysis prompt has no place name but an explicit range:
            # with a validated selected-location context it means a USER_LOCATION buffer
            # at that radius (never the old 2km region / service threshold default).
            parsed = parsed.model_copy(
                update={
                    "regionIntent": RegionIntent(
                        type="USER_LOCATION",
                        radiusMeters=implicit_range,
                        confidence=max(float(parsed.regionIntent.confidence or 0.0), 0.78),
                    )
                }
            )
        supported_types = set(self.application.applications.supported())
        if parsed.applicationType != "UNSUPPORTED" and parsed.applicationType not in supported_types:
            # 未提及设施类型/返回未知行业时采用默认行业；其他未注册类型按默认行业处理，保持既有宽松回退
            parsed = parsed.model_copy(update={"applicationType": default_type})
        parsed_intent_dump = parsed.model_dump(mode="json")
        region_intent_dump = parsed.regionIntent.model_dump(mode="json")
        warnings = _merge_warnings(list(parse_result.warnings))
        base: dict[str, Any] = {
            "token_usage": usage,
            "llm_audit": parse_result.llm_audit,
            "parse_source": parse_result.parse_source,
            "parse_warning": parse_result.parse_warning,
            "parsed_intent": parsed_intent_dump,
            "region_intent": region_intent_dump,
            "warnings": warnings,
            "skill_calls": [],
            "region_reused": False,
            "region_skill": None,
        }
        if parsed.applicationType == "UNSUPPORTED":
            default_strategy = self.application.applications.get(default_type)
            reason = parsed.unsupportedReason or f"当前版本仅支持{self._supported_summary()}场景。"
            reply = (
                f"暂时无法分析该需求：{reason} "
                f"你可以改为描述{default_strategy.facilityLabel}（{default_strategy.applicationType}）的覆盖或选址需求。"
            )
            base.update(
                {
                    "supported": False,
                    "reply": reply,
                    "ui_events": [{"type": "error_card", "data": {"code": "UNSUPPORTED_APPLICATION", "message": reply}}],
                    "region_resolved": None,
                    "region_error": None,
                    "clarifications": [],
                    "awaiting_clarification": False,
                    "needs_region": False,
                    "can_confirm": False,
                    "validation_errors": {},
                }
            )
            return base
        base.update({"supported": True, "application_type": parsed.applicationType})
        return base

    # ------------------------------------------------------ extract_parameters
    def extract_parameters(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        strategy = self._strategy_for(state)
        parsed_model = ParsedRequest.model_validate(state.get("parsed_intent") or {})
        extracted = self.parameter_governance.extract_new_parameters(
            strategy,
            parsed_model,
            prompt=state.get("user_message") or "",
            base_parameters=state.get("context_parameters") or {},
            allow_bare_count=True,
        )
        return {"extracted_parameters": extracted}

    # ---------------------------------------------------- resolve_region_intent
    def resolve_region_intent(self, state: AgentConversationState) -> dict[str, Any]:
        return self.region_resolver.resolve(state)

    # ------------------------------------------------------ resolve_parameters
    def resolve_parameters(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        strategy = self._strategy_for(state)
        extracted = state.get("extracted_parameters") or {}
        explicit_inputs, parsed_inputs, auto_inputs = self.parameter_governance.build_inputs(
            strategy,
            context_parameters=state.get("context_parameters") or {},
            new_parsed=extracted,
        )
        region_resolved = state.get("region_resolved") or {}
        area_square_meters = float(region_resolved.get("areaSquareMeters") or 0.0) if isinstance(region_resolved, dict) else 0.0
        governed = self.parameter_governance.resolve_parameters(
            strategy,
            explicit=explicit_inputs,
            parsed=parsed_inputs,
            auto=auto_inputs,
            region_area_square_meters=area_square_meters,
            auto_estimate_count=True,
            explicit_errors_as_clarifications=True,
        )
        return {
            "parameter_values": governed.parameters,
            "parameter_catalog": governed.parameter_catalog,
            "clarifications": governed.clarifications,
            "awaiting_clarification": governed.awaiting_clarification,
            "explicit_errors": governed.explicit_errors,
            "auto_start_requested": governed.auto_start_requested,
        }

    # ------------------------------------------------------- validate_parameters
    def validate_parameters(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        parameters = state.get("parameter_values") or {}
        clarifications = state.get("clarifications") or []
        region = state.get("region_resolved")
        region_error = state.get("region_error")
        strategy = self._strategy_for(state)
        facility_label = strategy.facilityLabel
        validation_errors = validate_governed_parameters(strategy, parameters, require_all=False)
        validation_passed = not validation_errors and not clarifications
        needs_region = region is None
        can_confirm = bool(region is not None and validation_passed)
        region_intent = state.get("region_intent") or {}
        reused = bool(state.get("region_reused")) or (region is not None and region_intent.get("type") == "NONE")

        if region is None and region_error:
            # Region/radius is the blocking question: keep the assistant reply short and
            # actionable. Parameters, AUTO rationale and long caveats stay in the API/audit
            # and can be shown after a valid region exists.
            reply = str(region_error.get("message") or "请补充分析区域。").rstrip("。；; ") + "。"
            if clarifications:
                reply += format_clarification_sentence(clarifications, facility_label=facility_label)
        else:
            parts: list[str] = []
            if region is not None:
                parts.append(format_region_reply(region, reused=reused, facility_label=facility_label))
            params_sentence = format_params_sentence(parameters, facility_label=facility_label)
            if params_sentence:
                parts.append(params_sentence)
            radius_note = _radius_semantics_note(region, parameters, facility_label=facility_label)
            if radius_note:
                parts.append(radius_note)
            auto_messages = [
                str(item.get("validationMessage")).strip()
                for name, item in parameters.items()
                if name != "newFacilityCount"
                and isinstance(item, dict)
                and item.get("source") == "AUTO_ESTIMATED"
                and item.get("validationMessage")
            ]
            if auto_messages:
                parts.append("自动评估依据：" + auto_messages[0].rstrip("。") + "。")
            if clarifications:
                parts.append(format_clarification_sentence(clarifications, facility_label=facility_label))
            elif can_confirm:
                parts.append("请核对区域与参数后，点击「开始分析」确认；只有服务端验证确认状态后才会创建并执行分析任务。")
            reply = "".join(parts)

        ui_events: list[dict[str, Any]] = []
        if region is not None:
            ui_events.append(
                {
                    "type": "region_resolved",
                    "data": {
                        key: region.get(key)
                        for key in (
                            "regionId",
                            "regionType",
                            "name",
                            "city",
                            "geometryType",
                            "areaSquareMeters",
                            "sourceCoordinateSystem",
                            "coordinateSystem",
                            "metricCrs",
                        )
                    },
                }
            )
        elif region_error:
            ui_events.append(
                {
                    "type": "clarification_required",
                    "data": {
                        "scope": "region",
                        "code": region_error.get("code"),
                        "message": region_error.get("message"),
                        "fields": [],
                    },
                }
            )
        if clarifications:
            ui_events.append({"type": "clarification_required", "data": {"scope": "parameters", "fields": clarifications}})
        if can_confirm and region is not None:
            ui_events.append(
                {
                    "type": "confirmation_required",
                    "data": {
                        "regionId": region.get("regionId"),
                        "parameters": {
                            name: {"value": item.get("effectiveValue"), "source": item.get("source")}
                            for name, item in parameters.items()
                            if item.get("validationStatus") == "VALID" and item.get("effectiveValue") is not None
                        },
                        "message": "等待用户确认后才会创建分析任务",
                    },
                }
            )
        ui_events.append({"type": "agent_text", "data": {"text": reply}})

        saved_parameters: dict[str, dict[str, Any]] = {}
        for name, item in parameters.items():
            if item.get("source") == "APPLICATION_DEFAULT":
                continue
            saved_parameters[name] = {"value": item.get("value"), "source": item.get("source")}
        app_type = str(state.get("application_type") or strategy.applicationType)
        draft = {
            "applicationType": app_type,
            "regionId": region.get("regionId") if region is not None else None,
            "regionIntent": region_intent,
            # Server-authoritative region snapshot for later draft edits/LLM context;
            # regionId alone cannot tell whether this is a resizable buffer.
            "regionResolved": dict(region) if isinstance(region, dict) else None,
            "parameters": saved_parameters,
            "updatedAt": state.get("updated_at"),
        }
        return {
            "validation_errors": validation_errors,
            "validation_passed": validation_passed,
            "needs_region": needs_region,
            "can_confirm": can_confirm,
            "reply": reply,
            "ui_events": ui_events,
            "draft": draft,
        }

    # -------------------------------------------------------- check_clarification
    def check_clarification(self, state: AgentConversationState) -> dict[str, Any]:
        """决定对话回合的出口：只回执/等待确认/进入已确认的任务创建。"""
        check_time_budget(state)
        if state.get("supported") is False:
            return {"next_action": "unsupported"}
        if state.get("awaiting_clarification") or state.get("needs_region"):
            return {"next_action": "needs_clarification"}
        if state.get("can_confirm") and state.get("validation_passed") and state.get("confirmation_requested"):
            return {"next_action": "execute"}
        if not state.get("confirmation_requested"):
            return {"next_action": "await_confirmation"}
        return {"next_action": "rejected"}

    # ---------------------------------------------------------- plan_capabilities
    def plan_capabilities(self, state: AgentConversationState) -> dict[str, Any]:
        """Planner 只能从 SkillRegistry 选择已注册且前置条件满足的能力（本阶段：task.create_analysis）。"""
        check_time_budget(state)
        if state.get("next_action") != "execute":
            return {}
        region = state.get("region_resolved")
        preconditions = {
            "application_supported": state.get("supported") is not False,
            "region_resolved": bool(region),
            "analysis_plan_ready": bool(state.get("validation_passed")),
        }
        check = self.skills.check("task.create_analysis", preconditions)
        tool_plan = build_analysis_tool_plan(state, self.skills)
        # 只有 task.create_analysis 与全部计划内 Registry 工具均满足时才允许进入 execute_tools
        selected = ["task.create_analysis"] if check.get("satisfied") and tool_plan["allRegisteredPreconditionsSatisfied"] else []
        rejected = [] if selected else ["task.create_analysis"]
        if not tool_plan["allRegisteredPreconditionsSatisfied"]:
            rejected = [*rejected, *[item["skill"] for item in tool_plan["toolPlan"] if item["status"] == "planned" and not item["satisfied"]]]
        plan = {
            "registryVersion": self.skills.registry_version,
            "preconditions": preconditions,
            "checks": [check],
            "selected": selected,
            "rejected": rejected,
            "registrySkillCount": len(self.skills.names()),
            "registeredSkills": self.skills.names(),
            "toolPlan": tool_plan["toolPlan"],
            "toolPlanVersion": tool_plan["toolPlanVersion"],
            "delegatedSkills": tool_plan["delegatedSkills"],
            "skippedSkills": tool_plan["skippedSkills"],
            "allRegisteredPreconditionsSatisfied": tool_plan["allRegisteredPreconditionsSatisfied"],
            "executionMode": tool_plan["executionMode"],
            "toolPlanNote": tool_plan["note"],
        }
        return {"capability_plan": plan, "planned_skills": selected}

    # ------------------------------------------------------------ execute_tools
    def execute_tools(self, state: AgentConversationState) -> dict[str, Any]:
        """执行 Planner 选择的白名单 Skill；本阶段仅 task.create_analysis（用户确认后）。"""
        check_time_budget(state)
        if state.get("next_action") != "execute":
            return {}
        grant = state.get("confirmation_grant")
        if not isinstance(grant, dict) or not grant.get("token"):
            reply = "创建分析任务前需要用户明确确认：请点击「开始分析」确认卡；LLM 不能代替用户确认。"
            events = list(state.get("ui_events") or []) + [
                {"type": "error_card", "data": {"code": "CONFIRMATION_REQUIRED", "message": reply}},
                {"type": "agent_text", "data": {"text": reply}},
            ]
            return {
                "task_created": None,
                "reply": reply,
                "ui_events": events,
                "can_confirm": False,
                "next_action": "confirmation_required",
            }
        existing_events = list(state.get("ui_events") or [])
        # 确认成功/失败后替换掉等待确认阶段的 confirmation_required/agent_text，保留 region_resolved 等上下文
        kept_events = [event for event in existing_events if event.get("type") not in ("confirmation_required", "agent_text")]
        warnings = list(state.get("warnings") or [])
        skill_calls = list(state.get("skill_calls") or [])
        planned = list(state.get("planned_skills") or [])
        region = state.get("region_resolved") or {}
        # 工具调用上限：固定无环对话图正常情况下每轮仅 1 次 task.create_analysis；此限制为未来多工具/循环扩展兜底
        max_tool_calls = int(getattr(self.application.settings, "agent_max_tool_calls", 4))
        used_tool_calls = int(state.get("tool_calls_used") or 0)
        if used_tool_calls >= max_tool_calls:
            reply = f"创建分析任务失败：本轮工具调用次数已达上限（{max_tool_calls} 次），未创建任务；请重试或新建会话。"
            events = kept_events + [{"type": "error_card", "data": {"code": "TOOL_CALL_LIMIT_EXCEEDED", "message": reply}}, {"type": "agent_text", "data": {"text": reply}}]
            return {
                "task_created": None,
                "skill_calls": skill_calls,
                "warnings": _merge_warnings(warnings, [reply]),
                "reply": reply,
                "ui_events": events,
                "can_confirm": False,
                "next_action": "task_failed",
                "tool_calls_used": used_tool_calls,
            }
        if "task.create_analysis" not in planned:
            reply = "创建分析任务失败：任务创建工具未通过能力规划/前置条件检查"
            events = kept_events + [{"type": "error_card", "data": {"code": "CAPABILITY_PLAN_REJECTED", "message": reply}}, {"type": "agent_text", "data": {"text": reply}}]
            return {"task_created": None, "reply": reply, "ui_events": events, "can_confirm": False, "next_action": "task_failed"}

        analysis_config: dict[str, dict[str, Any]] = {}
        parsed_parameters: dict[str, Any] = {}
        auto_parameters: dict[str, Any] = {}
        for name, item in (state.get("parameter_values") or {}).items():
            if item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
                continue
            if item.get("source") == "USER_EXPLICIT":
                analysis_config[name] = {"value": item.get("effectiveValue"), "source": "USER_EXPLICIT", "userConfirmed": True}
            elif item.get("source") == "LLM_PARSED":
                parsed_parameters[name] = item.get("effectiveValue")
            elif item.get("source") == "AUTO_ESTIMATED":
                auto_parameters[name] = item.get("effectiveValue")
            # APPLICATION_DEFAULT 不发送，由 TaskService/Strategy 按当前行业配置重新填默认值
        strategy = self._strategy_for(state)
        skill_input = {
            "sessionId": state.get("session_id"),
            "regionId": region.get("regionId"),
            "applicationType": strategy.applicationType,
            "userPrompt": state.get("task_prompt")
            or state.get("user_message")
            or f"分析当前区域{strategy.facilityLabel}覆盖情况",
            "dataMode": state.get("requested_data_mode"),
            "confirmed": True,
            "analysisConfig": analysis_config,
            "parsedParameters": parsed_parameters,
            "autoParameters": auto_parameters,
        }
        used_tool_calls += 1
        result = self.skills.execute(
            "task.create_analysis",
            skill_input,
            services=self.application,
            preconditions={"region_resolved": bool(region), "analysis_plan_ready": bool(state.get("validation_passed"))},
        )
        skill_calls.append(result.to_dict())
        if result.success and result.output:
            task = dict(result.output)
            reply = (
                f"已按确认的区域与参数创建分析任务：{task.get('taskId')}（数据模式 {task.get('requestedDataMode')}，状态 {task.get('status')}）。"
                "任务正在后台执行，阶段进度由任务 SSE 推送；结果就绪后右侧面板会自动加载。"
            )
            events = kept_events + [{"type": "task_created", "data": task}, {"type": "agent_text", "data": {"text": reply}}]
            return {
                "task_created": task,
                "skill_calls": skill_calls,
                "warnings": _merge_warnings(warnings),
                "reply": reply,
                "ui_events": events,
                "can_confirm": False,
                "next_action": "task_created",
                "tool_calls_used": used_tool_calls,
            }
        error = (result.error if result is not None else None) or {}
        code = str(error.get("code") or "TASK_CREATE_FAILED")
        message = str(error.get("message") or "创建分析任务失败")
        reply = f"创建分析任务失败：{message}"
        events = kept_events + [
            {"type": "error_card", "data": {"code": code, "message": reply}},
            {"type": "agent_text", "data": {"text": reply}},
        ]
        return {
            "task_created": None,
            "skill_calls": skill_calls,
            "warnings": _merge_warnings(warnings, [f"Skill task.create_analysis 执行状态 {result.status}：{message}"]),
            "reply": reply,
            "ui_events": events,
            "can_confirm": False,
            "next_action": "task_failed",
            "tool_calls_used": used_tool_calls,
        }


__all__ = ["ConversationNodes"]
