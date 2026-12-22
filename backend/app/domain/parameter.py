"""参数治理：来源优先级、校验与来源追踪。

规则（01/02/04/08 号文档）：
- 优先级固定：USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT。
- 每个参数保留 value/source/userConfirmed/validationStatus/effectiveValue。
- 用户显式值违反硬约束时不得被低优先级值静默覆盖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.domain.enums import ParameterSource, ValidationStatus

SOURCE_PRIORITY: dict[ParameterSource, int] = {
    ParameterSource.USER_EXPLICIT: 4,
    ParameterSource.LLM_PARSED: 3,
    ParameterSource.AUTO_ESTIMATED: 2,
    ParameterSource.APPLICATION_DEFAULT: 1,
}


class ParameterSpec:
    """参数规格（由行业应用策略提供）。"""

    def __init__(
        self,
        name: str,
        value_type: Literal["int", "float", "int_list"],
        description: str,
        *,
        required: bool = False,
        default: Any = None,
        minimum: float | None = None,
        maximum: float | None = None,
        exclusive_minimum: bool | None = None,
        unit: str | None = None,
        max_items: int | None = None,
    ) -> None:
        self.name = name
        self.value_type = value_type
        self.description = description
        self.required = required
        self.default = default
        self.minimum = minimum
        self.maximum = maximum
        self.exclusive_minimum = exclusive_minimum
        self.unit = unit
        self.max_items = max_items

    def validate(self, raw: Any) -> tuple[bool, Any, str | None]:
        """校验并归一化值。返回 (是否合法, 归一化值, 错误信息)。"""
        value = raw
        if self.value_type == "int":
            if isinstance(value, bool):
                return False, None, "必须是整数"
            if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
                value = int(value.strip())
            if not isinstance(value, int):
                return False, None, "必须是整数"
            if self.minimum is not None and value < self.minimum:
                return False, None, f"不能小于 {int(self.minimum)}"
            if self.maximum is not None and value > self.maximum:
                return False, None, f"不能大于 {int(self.maximum)}"
            return True, int(value), None
        if self.value_type == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False, None, "必须是数字"
            fval = float(value)
            if fval != fval or fval in (float("inf"), float("-inf")):
                return False, None, "必须是有限数字"
            if self.minimum is not None:
                if self.exclusive_minimum and fval <= self.minimum:
                    return False, None, f"必须大于 {self.minimum:g}"
                if not self.exclusive_minimum and fval < self.minimum:
                    return False, None, f"不能小于 {self.minimum:g}"
            if self.maximum is not None and fval > self.maximum:
                return False, None, f"不能大于 {self.maximum:g}"
            return True, fval, None
        if self.value_type == "int_list":
            if not isinstance(value, list) or not value:
                return False, None, "必须是非空整数列表"
            if self.max_items is not None and len(value) > self.max_items:
                return False, None, f"最多 {self.max_items} 项"
            normalized: list[int] = []
            for item in value:
                if isinstance(item, bool) or not isinstance(item, int):
                    return False, None, "列表元素必须是整数"
                if self.minimum is not None and item < self.minimum:
                    return False, None, f"列表元素不能小于 {int(self.minimum)}"
                if self.maximum is not None and item > self.maximum:
                    return False, None, f"列表元素不能大于 {int(self.maximum)}"
                normalized.append(int(item))
            return True, sorted(set(normalized)), None
        return False, None, "未知参数类型"

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "type": self.value_type,
            "description": self.description,
            "required": self.required,
            "default": self.default,
        }
        if self.minimum is not None:
            out["minimum"] = self.minimum
        if self.maximum is not None:
            out["maximum"] = self.maximum
        if self.unit:
            out["unit"] = self.unit
        return out


class ParameterValue(BaseModel):
    """API 契约中的参数对象。字段名与 05 号文档一致。"""

    model_config = ConfigDict(extra="allow")

    value: Any = None
    source: ParameterSource
    userConfirmed: bool = False
    validationStatus: ValidationStatus = ValidationStatus.PENDING
    effectiveValue: Any = None
    validationMessage: str | None = None


@dataclass
class ClarificationField:
    parameterName: str
    question: str
    reason: str
    suggestedValue: Any = None
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    allowedValues: list[Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "parameterName": self.parameterName,
            "question": self.question,
            "reason": self.reason,
            "suggestedValue": self.suggestedValue,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "unit": self.unit,
            "allowedValues": self.allowedValues,
        }


@dataclass
class ResolutionResult:
    parameters: dict[str, ParameterValue] = field(default_factory=dict)
    clarifications: list[ClarificationField] = field(default_factory=list)
    explicit_errors: dict[str, str] = field(default_factory=dict)

    @property
    def needs_clarification(self) -> bool:
        return bool(self.clarifications)

    def to_api(self) -> dict[str, Any]:
        return {name: p.model_dump(mode="json", exclude_none=True) for name, p in self.parameters.items()}


def validate_explicit_config(specs: list[ParameterSpec], explicit: dict[str, Any]) -> dict[str, str]:
    """创建任务/提交澄清时校验用户显式值；返回 {参数名: 错误原因}。未知参数也报错。"""
    errors: dict[str, str] = {}
    spec_map = {s.name: s for s in specs}
    for name, value in explicit.items():
        spec = spec_map.get(name)
        if spec is None:
            errors[name] = "未知参数"
            continue
        ok_flag, _, message = spec.validate(value)
        if not ok_flag:
            errors[name] = message or "参数不合法"
    return errors


def resolve_parameters(
    specs: list[ParameterSpec],
    explicit: dict[str, Any],
    parsed: dict[str, Any],
    defaults: dict[str, Any] | None = None,
    *,
    auto: dict[str, Any] | None = None,
) -> ResolutionResult:
    """按固定优先级逐参数合并并校验。

    优先级：USER_EXPLICIT > LLM_PARSED > AUTO_ESTIMATED（确定性自动评估，阶段 17）> APPLICATION_DEFAULT。
    - explicit 中的非法值：标记 INVALID，effectiveValue=None，记录 explicit_errors，不回落。
    - parsed 中的非法值：标记 NEEDS_CONFIRMATION，effectiveValue=None，进入澄清。
    - auto 为系统按规则自动评估的值；仅在用户/LLM 未提供该参数时生效（不覆盖用户或 LLM 意图）。
    - 必填参数缺失：不生成默认值，进入澄清。
    """
    overrides = defaults or {}
    auto_values = auto or {}
    result = ResolutionResult()
    for spec in specs:
        # 显式传入的 defaults 覆盖规格默认值；未传则使用 spec.default
        default_value = overrides[spec.name] if spec.name in overrides else spec.default
        chosen_raw: Any = None
        source: ParameterSource | None = None
        if spec.name in explicit and explicit[spec.name] is not None:
            chosen_raw = explicit[spec.name]
            source = ParameterSource.USER_EXPLICIT
        elif spec.name in parsed and parsed[spec.name] is not None:
            chosen_raw = parsed[spec.name]
            source = ParameterSource.LLM_PARSED
        elif auto_values.get(spec.name) is not None:
            chosen_raw = auto_values[spec.name]
            source = ParameterSource.AUTO_ESTIMATED
        elif default_value is not None:
            chosen_raw = default_value
            source = ParameterSource.APPLICATION_DEFAULT

        if source is None:
            if spec.required:
                missing_question = (
                    f"请提供 {spec.name}（优化预算/建议新增数量，最终推荐由 GIS/MCLP 计算）：{spec.description}"
                    if spec.name == "newFacilityCount"
                    else f"请提供 {spec.name}：{spec.description}"
                )
                result.clarifications.append(
                    ClarificationField(
                        parameterName=spec.name,
                        question=missing_question,
                        reason="缺少必填参数且没有安全默认值",
                        suggestedValue=spec.default,
                        minimum=spec.minimum,
                        maximum=spec.maximum,
                        unit=spec.unit,
                    )
                )
            continue

        ok_flag, normalized, message = spec.validate(chosen_raw)
        if ok_flag:
            result.parameters[spec.name] = ParameterValue(
                value=normalized,
                source=source,
                userConfirmed=source == ParameterSource.USER_EXPLICIT,
                validationStatus=ValidationStatus.VALID,
                effectiveValue=normalized,
                validationMessage=None,
            )
        elif source == ParameterSource.USER_EXPLICIT:
            result.parameters[spec.name] = ParameterValue(
                value=chosen_raw,
                source=source,
                userConfirmed=True,
                validationStatus=ValidationStatus.INVALID,
                effectiveValue=None,
                validationMessage=message,
            )
            result.explicit_errors[spec.name] = message or "参数不合法"
        elif source == ParameterSource.LLM_PARSED:
            result.parameters[spec.name] = ParameterValue(
                value=chosen_raw,
                source=source,
                userConfirmed=False,
                validationStatus=ValidationStatus.NEEDS_CONFIRMATION,
                effectiveValue=None,
                validationMessage=message,
            )
            result.clarifications.append(
                ClarificationField(
                    parameterName=spec.name,
                    question=(f"从需求中解析到的 {spec.name}={chosen_raw!r} 不满足约束（{message}）。请重新提供一个 {spec.description}。"),
                    reason=f"LLM 解析值未通过校验：{message}",
                    suggestedValue=spec.default,
                    minimum=spec.minimum,
                    maximum=spec.maximum,
                    unit=spec.unit,
                )
            )
        else:
            # 应用默认值/自动评估值非法：直接以 INVALID 暴露（不伪装为合法，也不静默回落）
            prefix = "自动评估值不合法" if source == ParameterSource.AUTO_ESTIMATED else "应用默认值不合法"
            result.parameters[spec.name] = ParameterValue(
                value=chosen_raw,
                source=source,
                userConfirmed=False,
                validationStatus=ValidationStatus.INVALID,
                effectiveValue=None,
                validationMessage=f"{prefix}：{message}",
            )
    return result
