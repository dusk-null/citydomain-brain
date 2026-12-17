"""参数优先级、校验与来源追踪测试。"""

from __future__ import annotations

from app.applications.pharmacy.strategy import get_pharmacy_strategy
from app.domain.enums import ParameterSource, ValidationStatus
from app.domain.parameter import ParameterSpec, resolve_parameters, validate_explicit_config


def _specs():
    return [
        ParameterSpec("newFacilityCount", "int", "新增设施数量", required=True, minimum=1, maximum=12, unit="个"),
        ParameterSpec("serviceThresholdMeters", "float", "服务半径", required=False, default=800.0, minimum=100.0, maximum=5000.0, unit="米"),
    ]


def test_explicit_overrides_llm_and_default():
    res = resolve_parameters(_specs(), {"serviceThresholdMeters": 1200, "newFacilityCount": 2}, {"newFacilityCount": 5, "serviceThresholdMeters": 600})
    assert res.parameters["newFacilityCount"].value == 2
    assert res.parameters["newFacilityCount"].source == ParameterSource.USER_EXPLICIT
    assert res.parameters["newFacilityCount"].userConfirmed is True
    assert res.parameters["newFacilityCount"].effectiveValue == 2
    assert res.parameters["serviceThresholdMeters"].effectiveValue == 1200.0
    assert res.parameters["serviceThresholdMeters"].source == ParameterSource.USER_EXPLICIT


def test_llm_overrides_default_and_marks_unconfirmed():
    res = resolve_parameters(_specs(), {"newFacilityCount": 2}, {"serviceThresholdMeters": 650.0})
    p = res.parameters["serviceThresholdMeters"]
    assert p.value == 650.0 and p.effectiveValue == 650.0
    assert p.source == ParameterSource.LLM_PARSED
    assert p.userConfirmed is False
    assert p.validationStatus == ValidationStatus.VALID


def test_default_only_fills_missing_parameter():
    res = resolve_parameters(_specs(), {"newFacilityCount": 2}, {})
    p = res.parameters["serviceThresholdMeters"]
    assert p.value == 800.0 and p.effectiveValue == 800.0
    assert p.source == ParameterSource.APPLICATION_DEFAULT
    assert p.userConfirmed is False


def test_invalid_user_value_not_silently_overridden_by_llm_or_default():
    res = resolve_parameters(_specs(), {"newFacilityCount": 99}, {"newFacilityCount": 2})
    p = res.parameters["newFacilityCount"]
    assert p.value == 99
    assert p.source == ParameterSource.USER_EXPLICIT
    assert p.validationStatus == ValidationStatus.INVALID
    assert p.effectiveValue is None
    assert res.explicit_errors
    assert res.needs_clarification is False


def test_invalid_llm_value_requires_confirmation_not_default():
    res = resolve_parameters(_specs(), {}, {"serviceThresholdMeters": 999999})
    p = res.parameters["serviceThresholdMeters"]
    assert p.source == ParameterSource.LLM_PARSED
    assert p.validationStatus == ValidationStatus.NEEDS_CONFIRMATION
    assert p.effectiveValue is None
    assert res.needs_clarification
    threshold_fields = [f for f in res.clarifications if f.parameterName == "serviceThresholdMeters"]
    assert len(threshold_fields) == 1
    field = threshold_fields[0]
    assert field.reason and field.question


def test_missing_required_parameter_asks_for_clarification_without_safe_default():
    res = resolve_parameters(_specs(), {}, {})
    assert "newFacilityCount" not in res.parameters
    assert res.needs_clarification
    field = res.clarifications[0]
    assert field.parameterName == "newFacilityCount"
    assert "没有安全默认值" in field.reason
    assert field.minimum == 1 and field.maximum == 12 and field.unit == "个"


def test_invalid_user_explicit_type_rejected():
    errors = validate_explicit_config(_specs(), {"newFacilityCount": "abc"})
    assert "newFacilityCount" in errors
    errors = validate_explicit_config(_specs(), {"unknownParameter": 1})
    assert "unknownParameter" in errors


def test_float_spec_rejects_bool_and_non_finite():
    spec = _specs()[1]
    for bad in (True, float("nan"), float("inf"), "800"):
        ok, _, _ = spec.validate(bad)
        assert not ok


def test_pharmacy_strategy_defaults_and_missing_required():
    strategy = get_pharmacy_strategy()
    res = strategy.resolve({}, {})
    assert res.needs_clarification
    assert [c.parameterName for c in res.clarifications] == ["newFacilityCount"]
    res2 = strategy.resolve({}, {"newFacilityCount": 3})
    assert res2.parameters["newFacilityCount"].source == ParameterSource.LLM_PARSED
    assert res2.parameters["serviceThresholdMeters"].effectiveValue == 800.0
    assert res2.parameters["serviceThresholdMeters"].source == ParameterSource.APPLICATION_DEFAULT
    # 药店权重来自配置文件而非通用空间模块
    assert abs(sum(strategy.weights.values()) - 1.0) < 1e-9
    assert strategy.scoring_version
