"""确定性后置校验（Post Validation，v1.0.0）。

对已完成任务的证据/报告/解释输出做独立于 LLM 的复核：
- schema（证据、报告、解释必要字段与类型）
- 参数规格二次校验（ParameterSpec.validate，防止非法值进入最终输出）
- 解释数值回查（所有数字必须出自结构化证据/模板摘要）
- 引用 ID 存在性（叙述中出现的 cand_/region_/task_ 必须存在于证据）
- 禁用表述（已批准/审批通过/可建设地块/可合法建设/真实人口覆盖率；明确否定的语境不算违规）

解释类问题由节点将 narration 回退为确定性模板；结构性/参数问题属于内部一致性失败，由节点显式抛错，不伪装成功。
"""

from __future__ import annotations

import re
from typing import Any

POST_VALIDATION_VERSION = "1.0.0"

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_ID_RE = re.compile(r"\b(?:cand|region|task)_[A-Za-z0-9]+\b")
_BANNED_PHRASES = ("已批准", "审批通过", "可建设地块", "可合法建设", "真实人口覆盖率")
_NEGATIONS = ("不", "非", "未", "无", "禁止", "避免", "不得", "不能", "不可", "并非", "不是", "不等于", "无需", "无须")


def _collect_numbers(value: Any, out: set[str]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(str(value))
        if isinstance(value, float):
            out.add(str(round(value, 2)))
            out.add(str(round(value, 1)))
            out.add(str(int(round(value))))
        return
    if isinstance(value, str):
        for token in _NUMBER_RE.findall(value):
            out.add(token)
            try:
                number = float(token)
                out.add(str(round(number, 2)))
                out.add(str(round(number, 1)))
                out.add(str(int(round(number))))
            except ValueError:
                pass
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, out)


def _collect_ids(value: Any, out: set[str]) -> None:
    if isinstance(value, str):
        out.update(_ID_RE.findall(value))
    elif isinstance(value, dict):
        for item in value.values():
            _collect_ids(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_ids(item, out)


def _contains_unnegated(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    for match in re.finditer(re.escape(phrase), text):
        prefix = text[max(0, match.start() - 14) : match.start()]
        # 若该禁用表述出现在“不得/不能/不等于/并非…”等否定语境（近 14 字内），不视为正向宣称
        if not any(neg in prefix for neg in _NEGATIONS):
            return True
    return False


def validate_outputs(
    *,
    evidence: dict[str, Any],
    report: dict[str, Any],
    explanation: dict[str, Any],
    template_summary: str,
    strategy: Any,
) -> dict[str, Any]:
    """返回结构化后置校验报告；纯函数，无副作用，便于单测与审计。"""
    errors: list[dict[str, Any]] = []

    def add(check: str, message: str, **details: Any) -> None:
        errors.append({"check": check, "message": message, **({"details": details} if details else {})})

    # ------------------------------------------------------------------ schema
    required_evidence = ("metrics", "parameters", "algorithms", "quality", "dataMode", "selectedCandidateIds")
    missing = [key for key in required_evidence if key not in evidence]
    if missing:
        add("schema", "证据缺少必要字段", missing=missing)
    elif not isinstance(evidence.get("metrics"), dict) or not isinstance(evidence.get("parameters"), dict):
        add("schema", "证据的 metrics/parameters 类型错误")
    if not isinstance(report, dict) or not isinstance(report.get("summary"), str) or not isinstance(report.get("sections"), list):
        add("schema", "报告 schema 不完整（需要 summary:str / sections:list）")
    if not isinstance(explanation, dict) or not isinstance(explanation.get("narration"), str) or not explanation.get("narration", "").strip():
        add("schema", "解释 schema 不完整（需要非空 narration:str）")
    schema_passed = not any(error["check"] == "schema" for error in errors)

    # --------------------------------------------------------------- parameters
    params = evidence.get("parameters") if isinstance(evidence.get("parameters"), dict) else {}
    invalid_params: list[dict[str, Any]] = []
    for spec in strategy.parameter_specs():
        item = params.get(spec.name)
        if not isinstance(item, dict):
            if spec.required:
                invalid_params.append({"parameter": spec.name, "message": "缺少必需参数"})
            continue
        value = item.get("effectiveValue")
        if value is not None:
            ok, normalized, message = spec.validate(value)
            if not ok:
                invalid_params.append({"parameter": spec.name, "value": value, "message": message or "参数不合法"})
            elif normalized != value and isinstance(normalized, float) and float(value) != float(normalized):
                invalid_params.append({"parameter": spec.name, "value": value, "message": "参数规范化不一致"})
            if item.get("validationStatus") not in ("VALID", None):
                invalid_params.append({"parameter": spec.name, "message": f"参数状态为 {item.get('validationStatus')} 但有有效值"})
        elif spec.required and item.get("validationStatus") == "VALID":
            invalid_params.append({"parameter": spec.name, "message": "VALID 参数缺少有效值"})
    if invalid_params:
        add("parameterSpecs", "最终证据中存在未通过 ParameterSpec 二次校验的参数", violations=invalid_params)
    parameter_passed = not invalid_params

    # --------------------------------------------------------------- explanation
    narration = str(explanation.get("narration") or "") if isinstance(explanation, dict) else ""
    allowed_numbers: set[str] = set()
    _collect_numbers(evidence, allowed_numbers)
    _collect_numbers(template_summary, allowed_numbers)
    offending_numbers = sorted({token for token in _NUMBER_RE.findall(narration) if token not in allowed_numbers and token.lstrip("-") not in allowed_numbers})
    if offending_numbers:
        add("numberGrounding", "解释包含无法在结构化证据/模板摘要中回查的数字", numbers=offending_numbers[:20])
    number_passed = not offending_numbers

    allowed_ids: set[str] = set()
    _collect_ids(evidence, allowed_ids)
    _collect_ids(template_summary, allowed_ids)
    used_ids = set(_ID_RE.findall(narration))
    unknown_ids = sorted(used_ids - allowed_ids)
    if unknown_ids:
        add("referenceIds", "解释引用了证据中不存在的 ID", ids=unknown_ids)
    ids_passed = not unknown_ids

    banned_hits: list[dict[str, str]] = []
    for source_name, text in (("narration", narration), ("report", str(report.get("summary") or "") + "\n" + str(report.get("markdown") or ""))):
        for phrase in _BANNED_PHRASES:
            if _contains_unnegated(text, phrase):
                banned_hits.append({"source": source_name, "phrase": phrase})
    if banned_hits:
        add("bannedClaims", "出现未加否定的禁用表述", violations=banned_hits)
    banned_passed = not banned_hits

    checks = [
        {"name": "schema", "passed": schema_passed},
        {"name": "parameterSpecs", "passed": parameter_passed},
        {"name": "numberGrounding", "passed": number_passed},
        {"name": "referenceIds", "passed": ids_passed},
        {"name": "bannedClaims", "passed": banned_passed},
    ]
    return {
        "version": POST_VALIDATION_VERSION,
        "passed": not errors,
        "checks": checks,
        "errors": errors,
        "fallbackApplied": False,
    }


__all__ = ["POST_VALIDATION_VERSION", "validate_outputs"]
