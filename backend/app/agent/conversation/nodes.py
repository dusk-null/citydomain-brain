"""对话 Agent 最小 LangGraph 节点（阶段 1）。

节点编排：parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters。
本阶段不创建任务；后续阶段在 validate_parameters 之后接 check_clarification / plan_capabilities / execute_tools 等。
节点只做编排/校验/调用 Application Service + 白名单 SkillRegistry；不实现 GIS 算法。
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent.conversation.planner import build_analysis_tool_plan
from app.agent.conversation.state import AgentConversationState
from app.agent.facility_count_planner import AUTO_FACILITY_RULE, AUTO_FACILITY_RULE_VERSION, estimate_new_facility_count
from app.agent.region_parser import is_user_location_prompt, normalize_admin_intent, parse_user_location_intent
from app.agent.schemas import RegionIntent
from app.agent.skills.base import SkillResult
from app.agent.skills.registry import SkillRegistry
from app.application.agent_budget import check_time_budget, check_token_budget
from app.application.ports import RequestParserPort
from app.application.services import ApplicationServices
from app.domain.parsing import parse_bare_count

logger = logging.getLogger(__name__)

_SOURCE_LABELS = {
    "USER_EXPLICIT": "用户显式输入",
    "LLM_PARSED": "LLM 解析·待确认",
    "AUTO_ESTIMATED": "自动评估·面积配额法",
    "APPLICATION_DEFAULT": "行业默认值",
}


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _area_km2(region: dict[str, Any]) -> str:
    return f"{float(region.get('areaSquareMeters') or 0.0) / 1_000_000.0:.2f}"


def _region_reply(region: dict[str, Any], *, reused: bool) -> str:
    region_type = str(region.get("regionType") or "")
    prefix = "已沿用当前区域" if reused else "已解析区域"
    if region_type == "USER_DRAWING":
        source = region.get("sourceCoordinateSystem") or "WGS84"
        return (
            f"已锁定你绘制的区域：{region.get('geometryType')}，面积约 {_area_km2(region)} km²，"
            f"顶点 {region.get('vertexCount')} 个（源坐标 {source} → 内部 WGS84）。已在地图上定位该区域。"
        )
    if region_type == "ADMINISTRATIVE":
        name = region.get("name") or "行政区"
        city = region.get("city") or ""
        display = f"{city}{name}" if city and not name.startswith(city) else name
        if name.endswith(("省", "自治区", "特别行政区")):
            level_label = "省/自治区"
        elif name.endswith("市"):
            level_label = "地级市"
        else:
            level_label = "区/县"
        return (
            f"{prefix}：{display}（行政区·{level_label}；高德 GCJ-02 → 内部 WGS84；"
            f"{region.get('geometryType')}，面积约 {_area_km2(region)} km²）。已在地图上定位该区域。"
        )
    if region_type == "ADDRESS_BUFFER":
        radius = _fmt(region.get("radiusMeters")) if region.get("radiusMeters") is not None else "?"
        if region.get("sourceProvider") == "USER_LOCATION":
            return (
                f"已根据你的当前位置解析分析区域：我的位置附近 {radius} 米（浏览器定位 WGS84 → 内部 WGS84；"
                f"服务端米制缓冲区 {region.get('geometryType')}，面积约 {_area_km2(region)} km²）。已在地图上定位该区域。"
            )
        return (
            f"{prefix}：{region.get('name') or region.get('formattedAddress') or '地址'}（地址 + 半径 {radius} 米；"
            f"服务端米制缓冲区 {region.get('geometryType')}，面积约 {_area_km2(region)} km²；高德 GCJ-02 → 内部 WGS84）。"
            "已在地图上定位该区域。"
        )
    return f"{prefix}：{region.get('name') or region.get('regionId')}（{region.get('geometryType')}，约 {_area_km2(region)} km²）。已在地图上定位该区域。"


def _params_sentence(parameters: dict[str, dict[str, Any]]) -> str:
    parts: list[str] = []
    for name, item in parameters.items():
        source = str(item.get("source") or "")
        source_label = _SOURCE_LABELS.get(source, source)
        if item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
            continue
        if name == "serviceThresholdMeters":
            parts.append(f"服务半径 {_fmt(item.get('effectiveValue'))} 米（{source_label}）")
        elif name == "newFacilityCount":
            if int(item["effectiveValue"]) == 0:
                parts.append(f"仅分析现状，不推荐新增药店（{source_label}）")
            else:
                parts.append(f"推荐新增药店 {int(item['effectiveValue'])} 家（{source_label}）")
        else:
            parts.append(f"{name} = {_fmt(item.get('effectiveValue'))}（{source_label}）")
    return "参数：" + "；".join(parts) + "。" if parts else ""


def _clarification_sentence(clarifications: list[dict[str, Any]]) -> str:
    asks: list[str] = []
    for field in clarifications:
        name = field.get("parameterName")
        if name == "newFacilityCount":
            asks.append("请补充推荐新增的药店数量（0–12 家；0 表示只分析现状、不推荐新增），可直接回复“只分析现状”或“推荐 2 家”")
        elif name == "serviceThresholdMeters":
            unit = field.get("unit") or "米"
            asks.append(
                f"请补充药店服务半径（{field.get('minimum') or 100}–{field.get('maximum') or 5000} {unit}），例如“服务半径 800 米”"
            )
        else:
            asks.append(str(field.get("question") or f"请补充 {name}"))
    return "还需要补充：" + "；".join(asks) + "。"


def _merge_warnings(*groups: Any) -> list[str]:
    merged: list[str] = []
    for group in groups:
        if not group:
            continue
        for item in group if isinstance(group, list) else [group]:
            if item and item not in merged:
                merged.append(str(item))
    return merged


class ConversationNodes:
    def __init__(self, *, application: ApplicationServices, parser: RequestParserPort, skills: SkillRegistry) -> None:
        self.application = application
        self.parser = parser
        self._skills = skills

    @property
    def skills(self) -> SkillRegistry:
        return self._skills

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
                    "applicationType": "PHARMACY",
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
            reply = "请输入你的分析需求，例如“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”。"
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
        outcome = self.parser.parse(prompt, "PHARMACY")
        # Token 预算：LLM 返回后立即校验；超限则不采用该结果（不进入区域/参数/任务创建）
        usage = outcome.token_usage or {}
        check_token_budget(usage, int(getattr(self.application.settings, "agent_max_tokens_per_turn", 0)))
        check_time_budget(state)
        parsed = outcome.parsed
        parsed_dump = parsed.model_dump(mode="json")
        region_intent_dump = parsed.regionIntent.model_dump(mode="json")
        warnings = _merge_warnings([outcome.warning] if outcome.warning else [])
        base: dict[str, Any] = {
            "token_usage": usage,
            "llm_audit": {
                "source": outcome.source,
                "skipped": False,
                "model": outcome.model,
                "temperature": outcome.temperature,
                "seed": outcome.seed,
                "promptVersion": outcome.prompt_version,
                "rawOutput": outcome.raw_output,
                "tokenUsage": usage,
                "attempts": outcome.attempts,
                "fallbackReason": outcome.fallback_reason or outcome.warning,
                "validation": {
                    "status": "PASSED" if outcome.source == "LLM" else ("NOT_CALLED" if outcome.source == "RULE" else "FALLBACK_TO_RULE"),
                    "errors": [],
                },
            },
            "parse_source": outcome.source,
            "parse_warning": outcome.warning,
            "parsed_intent": parsed_dump,
            "region_intent": region_intent_dump,
            "warnings": warnings,
            "skill_calls": [],
            "region_reused": False,
            "region_skill": None,
        }
        if parsed.applicationType == "UNSUPPORTED":
            reason = parsed.unsupportedReason or "当前版本仅支持药店（PHARMACY）场景。"
            reply = f"暂时无法分析该需求：{reason} 你可以改为描述药店（PHARMACY）的覆盖或选址需求。"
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
        base.update({"supported": True, "application_type": "PHARMACY"})
        return base

    # ------------------------------------------------------ extract_parameters
    def extract_parameters(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        parsed = state.get("parsed_intent") or {}
        extracted: dict[str, Any] = {}
        for name in ("newFacilityCount", "serviceThresholdMeters"):
            value = parsed.get(name)
            if value is not None:
                extracted[name] = value
        # 澄清追问的短回答（“2” / “两家”）：仅当上下文没有有效 newFacilityCount 且本轮 prompt 是纯数量回答
        if "newFacilityCount" not in extracted:
            strategy = self.application.applications.get("PHARMACY")
            spec = next((item for item in strategy.parameter_specs() if item.name == "newFacilityCount"), None)
            base_entry = (state.get("context_parameters") or {}).get("newFacilityCount") or {}
            base_value = base_entry.get("value") if isinstance(base_entry, dict) else None
            base_source = base_entry.get("source") if isinstance(base_entry, dict) else None
            base_count_valid = bool(base_value is not None and spec is not None and spec.validate(base_value)[0])
            # 上下文无有效数量，或当前数量只是系统 AUTO_ESTIMATED 默认值：允许用户用“2/两家”等纯数量短回答覆盖自动评估
            if spec is not None and (not base_count_valid or base_source == "AUTO_ESTIMATED"):
                value = parse_bare_count(state.get("user_message") or "")
                if value is not None:
                    extracted["newFacilityCount"] = value
        return {"extracted_parameters": extracted}

    # ---------------------------------------------------- resolve_region_intent
    def resolve_region_intent(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        base_region_id = state.get("base_region_id")
        override_region_id = state.get("region_override_id")
        if override_region_id:
            # 阶段 24：LLM tool loop 已实际调用 Region Skill 并返回 regionId；
            # 本工作流强制用该区域走 region.use_current_drawing 校验，不重新地理编码/改用户参数解析结果。
            intent = RegionIntent(type="DRAWING_REFERENCE")
            base_region_id = override_region_id
        else:
            intent = RegionIntent.model_validate(state.get("region_intent") or {})
        prompt_text = state.get("user_message") or ""
        if is_user_location_prompt(prompt_text):
            # 明确说“我的位置/当前位置”时优先使用前端上送的浏览器定位，绝不复用旧会话草稿区域
            intent = parse_user_location_intent(prompt_text)
            override_region_id = None
        preconditions = {
            "application_supported": True,
            "current_region_available": bool(base_region_id),
        }
        skill_calls: list[dict[str, Any]] = list(state.get("skill_calls") or [])
        warnings: list[str] = list(state.get("warnings") or [])

        def call_skill(name: str, raw_input: dict[str, Any]) -> SkillResult:
            result = self.skills.execute(name, raw_input, container=self.application, preconditions=preconditions)
            skill_calls.append(result.to_dict())
            if result.error:
                warnings.append(f"Skill {name} 执行状态 {result.status}：{result.error.get('message')}")
            return result

        def finish(result: SkillResult | None, *, generated_skill: str | None = None) -> dict[str, Any]:
            if result is not None and result.success and result.output:
                region = result.output.get("region") or {}
                # “已沿用当前区域”仅用于用户未表达新区域、静默沿用会话区域的场景；
                # 明确指代/手动选择/当前区域 skill 复用不应改变回执措辞（与 /agent/parse 语义一致）。
                reused = bool(intent.type == "NONE" and base_region_id and region.get("regionId") == base_region_id)
                return {
                    "region_resolved": region,
                    "region_error": None,
                    "region_reused": reused,
                    "region_skill": result.name,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            error = (result.error if result is not None else None) or {}
            code = str(error.get("code") or "REGION_RESOLUTION_FAILED")
            message = str(error.get("message") or "区域解析失败")
            return {
                "region_resolved": None,
                "region_error": {"code": code, "message": message},
                "region_reused": False,
                "region_skill": result.name if result is not None else generated_skill,
                "skill_calls": skill_calls,
                "warnings": _merge_warnings(warnings),
            }

        if intent.type == "USER_LOCATION":
            location = state.get("user_location") or {}
            try:
                longitude = float(location.get("longitude"))
                latitude = float(location.get("latitude"))
                accuracy = float(location.get("accuracy") or 0.0)
            except (TypeError, ValueError):
                location = {}
            if not location:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "LOCATION_REQUIRED",
                        "message": "你提到了当前位置，但本轮还没有拿到浏览器定位（或尚未授权）。请在浏览器允许位置权限后重试，或直接告诉我地点（例如“新乡市牧野区…”）",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            radius = intent.radiusMeters
            if radius is None:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_REQUIRED",
                        "message": "已识别你的当前位置，还需要分析范围半径，例如“我当前位置附近 1 公里”或“离我 500 米内的药店”。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            if radius <= 0 or radius > 50_000:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_INVALID",
                        "message": "当前位置周边的分析范围必须在 0–50000 米之间，请重新告诉我一个合理半径。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            result = call_skill(
                "region.resolve_user_location",
                {"longitude": longitude, "latitude": latitude, "radiusMeters": float(radius), "accuracyMeters": max(0.0, accuracy)},
            )
            out = finish(result)
            out["region_intent"] = intent.model_dump(mode="json")
            return out

        if intent.type == "ADMINISTRATIVE":
            normalized = normalize_admin_intent(intent)
            if not normalized.name:
                return {
                    "region_resolved": None,
                    "region_error": {
                        "code": "ADMIN_NAME_REQUIRED",
                        "message": "没有识别到具体的行政区名称，请补充完整名称，例如“深圳市南山区”或“广东省”。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            level = normalized.level if normalized.level in ("DISTRICT", "CITY", "PROVINCE") else "DISTRICT"
            result = call_skill(
                "region.resolve_administrative",
                {"name": normalized.name, "city": normalized.city, "level": level},
            )
            if not result.success and result.error and result.error.get("code") == "REGION_NOT_FOUND":
                # 不猜测默认城市：保留高德返回的歧义/未找到信息，并提示补充上级城市
                result.error["message"] = f"{result.error.get('message')}（请补充上级城市或使用完整名称，例如“深圳市南山区”；不会猜测默认城市）"
            return finish(result)

        if intent.type == "ADDRESS_BUFFER":
            address = (intent.address or "").strip()
            if not address:
                return {
                    "region_resolved": None,
                    "region_error": {"code": "ADDRESS_REQUIRED", "message": "请告诉我地址或地标名称，例如“河南师范大学平原湖校区附近 3 公里”。"},
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            radius = intent.radiusMeters
            if radius is None:
                return {
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_REQUIRED",
                        "message": f"已识别地址“{address}”，还需要分析范围半径。请补充，例如“{address}附近 3 公里”。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            if radius <= 0 or radius > 50_000:
                return {
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_INVALID",
                        "message": f"地址“{address}”周边的分析范围必须在 0–50000 米之间，请重新告诉我一个合理半径。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            result = call_skill(
                "region.resolve_address_buffer",
                {"address": address, "city": intent.city or None, "radiusMeters": float(radius)},
            )
            return finish(result)

        if intent.type == "DRAWING_REFERENCE":
            # 没有当前区域时仍调用白名单 Skill，由 Registry 的 current_region_available 前置条件拒绝（可审计）
            result = self.skills.execute(
                "region.use_current_drawing",
                {"regionId": base_region_id or ""},
                container=self.application,
                preconditions=preconditions,
            )
            skill_calls.append(result.to_dict())
            if result.error:
                warnings.append(f"Skill {result.name} 执行状态 {result.status}：{result.error.get('message')}")
            if not result.success:
                error_code = (result.error or {}).get("code")
                if error_code in ("SKILL_PRECONDITION_FAILED", "REGION_NOT_FOUND", "SKILL_INPUT_INVALID"):
                    return {
                        "region_resolved": None,
                        "region_error": {
                            "code": "DRAWING_REGION_MISSING",
                            "message": "当前还没有可指代的绘制/已选区域（或区域已过期）。请先在地图上绘制区域，或告诉我行政区、地址 + 半径。",
                        },
                        "region_reused": False,
                        "region_skill": result.name,
                        "skill_calls": skill_calls,
                        "warnings": _merge_warnings(warnings),
                    }
                    # 其他 Skill 失败保留原始错误码，由 finish 处理
            return finish(result)

        if intent.type == "NONE" and base_region_id:
            result = call_skill("region.use_current_drawing", {"regionId": base_region_id})
            return finish(result)

        return {
            "region_resolved": None,
            "region_error": {
                "code": "REGION_REQUIRED",
                "message": "还没有选择分析区域。请告诉我要分析的区域，例如“深圳市南山区”“河南师范大学平原湖校区附近 3 公里”，或先在地图上绘制区域后再告诉我。",
            },
            "region_reused": False,
            "region_skill": None,
            "skill_calls": skill_calls,
            "warnings": _merge_warnings(warnings),
        }

    # ------------------------------------------------------ resolve_parameters
    def resolve_parameters(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        strategy = self.application.applications.get("PHARMACY")
        specs = strategy.parameter_specs()
        known_names = {spec.name for spec in specs}
        explicit_inputs: dict[str, Any] = {}
        parsed_inputs: dict[str, Any] = {}
        auto_inputs: dict[str, Any] = {}
        extracted = state.get("extracted_parameters") or {}
        for name, entry in (state.get("context_parameters") or {}).items():
            if name not in known_names or name in extracted or not isinstance(entry, dict):
                continue
            value = entry.get("value")
            if value is None:
                continue
            source = entry.get("source")
            if source == "USER_EXPLICIT":
                explicit_inputs[name] = value
            elif source == "LLM_PARSED":
                parsed_inputs[name] = value
            elif source == "AUTO_ESTIMATED":
                auto_inputs[name] = value
        for name, value in extracted.items():
            if name in known_names and value is not None:
                parsed_inputs[name] = value
                explicit_inputs.pop(name, None)
        resolution = strategy.resolve(explicit_inputs, parsed_inputs, auto_inputs)
        clarifications: list[dict[str, Any]] = [field.to_dict() for field in resolution.clarifications]
        spec_map = {spec.name: spec for spec in specs}

        # 阶段 17：用户/LLM 都没有给出 newFacilityCount 时，不再追问；由确定性「区域面积配额法」自动评估。
        # 注意：这条默认只补 missing 的 newFacilityCount；用户/LLM 显式给出（含非法值）时绝不覆盖。
        parameter_values: dict[str, Any] = resolution.to_api()
        count_item = parameter_values.get("newFacilityCount")
        count_valid = isinstance(count_item, dict) and count_item.get("validationStatus") == "VALID" and count_item.get("effectiveValue") is not None
        count_supplied = "newFacilityCount" in explicit_inputs or "newFacilityCount" in parsed_inputs or "newFacilityCount" in auto_inputs
        region_resolved = state.get("region_resolved") or {}
        area_square_meters = float(region_resolved.get("areaSquareMeters") or 0.0) if isinstance(region_resolved, dict) else 0.0
        if not count_supplied and not count_valid and region_resolved and area_square_meters > 0:
            threshold_item = parameter_values.get("serviceThresholdMeters") or {}
            threshold_value = threshold_item.get("effectiveValue") if isinstance(threshold_item, dict) else None
            if threshold_value is None:
                service_spec = spec_map.get("serviceThresholdMeters")
                threshold_value = service_spec.default if service_spec is not None else 800.0
            k_value, rationale = estimate_new_facility_count(area_square_meters, float(threshold_value))
            count_spec = spec_map.get("newFacilityCount")
            ok_flag, normalized, error_message = count_spec.validate(k_value) if count_spec is not None else (True, k_value, None)
            if ok_flag:
                parameter_values["newFacilityCount"] = {
                    "value": normalized,
                    "source": "AUTO_ESTIMATED",
                    "userConfirmed": False,
                    "validationStatus": "VALID",
                    "effectiveValue": normalized,
                    "validationMessage": rationale,
                    "autoRule": AUTO_FACILITY_RULE,
                    "autoRuleVersion": AUTO_FACILITY_RULE_VERSION,
                }
                clarifications = [c for c in clarifications if c.get("parameterName") != "newFacilityCount"]
            else:
                logger.warning("自动评估 newFacilityCount 未通过规格校验：%s", error_message)
        for name, message in resolution.explicit_errors.items():
            spec = spec_map.get(name)
            clarifications.append(
                {
                    "parameterName": name,
                    "question": f"参数 {name} 的显式输入不合法（{message}）。请重新提供{('：' + spec.description) if spec else '合法值'}。",
                    "reason": f"用户显式参数未通过校验：{message}",
                    "suggestedValue": spec.default if spec else None,
                    "minimum": spec.minimum if spec else None,
                    "maximum": spec.maximum if spec else None,
                    "unit": spec.unit if spec else None,
                    "allowedValues": None,
                }
            )
        # 写操作保护：即使系统自动评估了新增数量，也必须由用户显式确认；不再根据“分析…”等模糊意图自动开始任务。
        auto_start_requested = False
        return {
            "parameter_values": parameter_values,
            "parameter_catalog": strategy.parameter_schema(),
            "clarifications": clarifications,
            "awaiting_clarification": bool(clarifications),
            "explicit_errors": dict(resolution.explicit_errors),
            "auto_start_requested": auto_start_requested,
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
        validation_errors: dict[str, str] = {}
        for name, item in parameters.items():
            if item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
                validation_errors[name] = str(item.get("validationMessage") or "缺少有效值")
        validation_passed = not validation_errors and not clarifications
        needs_region = region is None
        can_confirm = bool(region is not None and validation_passed)
        region_intent = state.get("region_intent") or {}
        reused = bool(state.get("region_reused")) or (region is not None and region_intent.get("type") == "NONE")

        parts: list[str] = []
        if region is not None:
            parts.append(_region_reply(region, reused=reused))
        elif region_error:
            parts.append(f"区域解析未完成：{str(region_error.get('message') or '区域解析失败').rstrip('。；; ')}。")
        params_sentence = _params_sentence(parameters)
        if params_sentence:
            parts.append(params_sentence)
        auto_messages = [
            str(item.get("validationMessage")).strip()
            for item in parameters.values()
            if isinstance(item, dict) and item.get("source") == "AUTO_ESTIMATED" and item.get("validationMessage")
        ]
        if auto_messages:
            parts.append("自动评估依据：" + auto_messages[0].rstrip("。") + "。")
        if clarifications:
            parts.append(_clarification_sentence(clarifications))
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
        draft = {
            "regionId": region.get("regionId") if region is not None else None,
            "regionIntent": region_intent,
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
        skill_input = {
            "sessionId": state.get("session_id"),
            "regionId": region.get("regionId"),
            "applicationType": "PHARMACY",
            "userPrompt": state.get("task_prompt") or state.get("user_message") or "分析当前区域药店覆盖情况",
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
            container=self.application,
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
