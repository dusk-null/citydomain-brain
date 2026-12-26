"""统一参数治理：参数来源优先级、校验、缺失/冲突澄清、确定性自动评估。

优先级保持既有业务契约：USER_EXPLICIT > LLM_PARSED > AUTO_ESTIMATED > APPLICATION_DEFAULT。
ConversationNodes、WorkflowNodes、AgentParseService 共用同一实现，不在节点内重复治理。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.domain.facility_count import AUTO_FACILITY_RULE, AUTO_FACILITY_RULE_VERSION, estimate_new_facility_count
from app.domain.parameter import ParameterValue
from app.domain.parsing import ParsedRequest, parse_bare_count

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GovernedParameters:
    parameters: dict[str, dict[str, Any]]
    parameter_catalog: list[dict[str, Any]] = field(default_factory=list)
    clarifications: list[dict[str, Any]] = field(default_factory=list)
    explicit_errors: dict[str, str] = field(default_factory=dict)
    awaiting_clarification: bool = False
    auto_start_requested: bool = False
    parameter_models: dict[str, ParameterValue] = field(default_factory=dict, repr=False)

    def validation_errors(self, strategy: Any, *, require_all: bool = False) -> dict[str, str]:
        return validate_governed_parameters(strategy, self.parameters, require_all=require_all)


def validate_governed_parameters(
    strategy: Any, parameters: dict[str, dict[str, Any]], *, require_all: bool = False
) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not require_all:
        for name, item in parameters.items():
            if item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
                errors[name] = str(item.get("validationMessage") or "缺少有效值")
        return errors
    for spec in strategy.parameter_specs():
        item = parameters.get(spec.name)
        if not item or item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
            errors[spec.name] = str((item or {}).get("validationMessage") or "缺少有效值")
    return errors


class ParameterGovernanceService:
    def extract_new_parameters(
        self,
        strategy: Any,
        parsed: ParsedRequest | dict[str, Any],
        *,
        prompt: str,
        base_parameters: dict[str, dict[str, Any]] | None = None,
        allow_bare_count: bool = True,
    ) -> dict[str, Any]:
        parsed_model = parsed if isinstance(parsed, ParsedRequest) else ParsedRequest.model_validate(parsed or {})
        extracted: dict[str, Any] = {}
        if parsed_model.newFacilityCount is not None:
            extracted["newFacilityCount"] = parsed_model.newFacilityCount
        if parsed_model.serviceThresholdMeters is not None:
            extracted["serviceThresholdMeters"] = parsed_model.serviceThresholdMeters
        if allow_bare_count and "newFacilityCount" not in extracted:
            specs = strategy.parameter_specs()
            count_spec = next((item for item in specs if item.name == "newFacilityCount"), None)
            base_entry = (base_parameters or {}).get("newFacilityCount") or {}
            base_value = base_entry.get("value") if isinstance(base_entry, dict) else None
            base_source = base_entry.get("source") if isinstance(base_entry, dict) else None
            base_valid = bool(base_value is not None and count_spec is not None and count_spec.validate(base_value)[0])
            # A standalone number / “三家” in a draft follow-up is an explicit correction,
            # even when the previous count was already USER_EXPLICIT or LLM_PARSED.
            # Full initial prompts do not match the anchored parse_bare_count grammar.
            if count_spec is not None and (not base_valid or base_source == "AUTO_ESTIMATED" or parse_bare_count(prompt or "") is not None):
                value = parse_bare_count(prompt or "")
                if value is not None:
                    extracted["newFacilityCount"] = value
        return extracted

    def build_inputs(
        self,
        strategy: Any,
        *,
        context_parameters: dict[str, dict[str, Any]] | None,
        new_parsed: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        known_names = {spec.name for spec in strategy.parameter_specs()}
        explicit_inputs: dict[str, Any] = {}
        parsed_inputs: dict[str, Any] = {}
        auto_inputs: dict[str, Any] = {}
        for name, entry in (context_parameters or {}).items():
            if name not in known_names or name in new_parsed or not isinstance(entry, dict):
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
                # AUTO_ESTIMATED 是按“当前区域面积/当前参数”派生的估算值，不是用户意图。
                # 绝不能把上一轮 2km 面积算出的 k=3 带到新的 1km 区域；每轮按当前区域重算。
                if name != "newFacilityCount":
                    auto_inputs[name] = value
        for name, value in new_parsed.items():
            if name in known_names and value is not None:
                parsed_inputs[name] = value
                explicit_inputs.pop(name, None)
        return explicit_inputs, parsed_inputs, auto_inputs

    def extraction_from_task(
        self,
        *,
        parsed_intent: dict[str, Any] | None,
        carried_parsed: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Task 图使用：已确认的 carried parsed 优先于 task prompt 的再次解析；不重新执行裸数量解析。"""
        extracted_raw = (parsed_intent or {}).get("extracted", {}) if isinstance(parsed_intent, dict) else {}
        carried = carried_parsed or {}
        extracted: dict[str, Any] = {}
        for name in ("newFacilityCount", "serviceThresholdMeters"):
            if name in carried and carried[name] is not None:
                extracted[name] = carried[name]
            elif extracted_raw.get(name) is not None:
                extracted[name] = extracted_raw.get(name)
        return extracted

    def resolve_parameters(
        self,
        strategy: Any,
        *,
        explicit: dict[str, Any],
        parsed: dict[str, Any],
        auto: dict[str, Any] | None = None,
        region_area_square_meters: float | None = None,
        auto_estimate_count: bool = True,
        explicit_errors_as_clarifications: bool = True,
    ) -> GovernedParameters:
        resolution = strategy.resolve(explicit, parsed, auto=auto or {})
        clarifications: list[dict[str, Any]] = [field_item.to_dict() for field_item in resolution.clarifications]
        parameter_values: dict[str, Any] = resolution.to_api()
        specs = strategy.parameter_specs()
        spec_map = {spec.name: spec for spec in specs}
        count_item = parameter_values.get("newFacilityCount")
        count_valid = isinstance(count_item, dict) and count_item.get("validationStatus") == "VALID" and count_item.get("effectiveValue") is not None
        count_supplied = "newFacilityCount" in explicit or "newFacilityCount" in parsed or "newFacilityCount" in (auto or {})
        area = float(region_area_square_meters or 0.0)
        if auto_estimate_count and not count_supplied and not count_valid and area > 0:
            threshold_item = parameter_values.get("serviceThresholdMeters") or {}
            threshold_value = threshold_item.get("effectiveValue") if isinstance(threshold_item, dict) else None
            if threshold_value is None:
                service_spec = spec_map.get("serviceThresholdMeters")
                threshold_value = service_spec.default if service_spec is not None else 800.0
            k_value, rationale = estimate_new_facility_count(area, float(threshold_value))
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
        if auto_estimate_count and not count_supplied and not count_valid and area <= 0:
            # The area/buffer radius is not resolved yet, so AUTO count cannot be computed.
            # Ask only for the blocking region/radius first; once resolved, the AUTO budget
            # is estimated deterministically and is not shown as a clarification.
            clarifications = [c for c in clarifications if c.get("parameterName") != "newFacilityCount"]
        if explicit_errors_as_clarifications:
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
        return GovernedParameters(
            parameters=parameter_values,
            parameter_catalog=strategy.parameter_schema(),
            clarifications=clarifications,
            explicit_errors=dict(resolution.explicit_errors),
            awaiting_clarification=bool(clarifications),
            auto_start_requested=False,
            parameter_models=dict(resolution.parameters),
        )


__all__ = ["GovernedParameters", "ParameterGovernanceService", "validate_governed_parameters"]
