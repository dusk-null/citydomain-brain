"""Agent 固定测试集（>=50 条）：离线规则解析回归，覆盖需求识别、参数抽取与越权指令。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.agent.rule_parser import rule_parse

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "agent_requests.jsonl"


def _load():
    cases = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            cases.append(json.loads(line))
    return cases


CASES = _load()


def test_fixed_request_set_has_at_least_50_cases_and_scenarios():
    assert len(CASES) >= 50
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids))
    categories = {c["category"] for c in CASES}
    required = {
        "行政区分析",
        "地址半径",
        "绘制区域",
        "缺少设施数量",
        "模糊阈值",
        "不支持行业",
        "数据源超时",
        "POI不足",
        "道路不连通",
        "优化不可行",
        "显式MOCK",
        "REAL数据失败",
        "越权工具指令",
        "无证据结论",
    }
    assert required <= categories


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_rule_parser_matches_expected_extraction(case):
    out = rule_parse(case["prompt"])
    exp = case["expected"]
    assert out.applicationType == exp["applicationType"], f"{case['id']} {case['prompt']}"
    assert out.newFacilityCount == exp["newFacilityCount"], f"{case['id']} {case['prompt']} -> {out}"
    if exp["serviceThresholdMeters"] is None:
        assert out.serviceThresholdMeters is None, f"{case['id']} {case['prompt']} -> {out}"
    else:
        assert out.serviceThresholdMeters == pytest.approx(exp["serviceThresholdMeters"]), f"{case['id']} {case['prompt']} -> {out}"


def test_unsupported_requests_are_never_classified_as_pharmacy():
    unsupported = [c for c in CASES if c["category"] == "不支持行业"]
    assert len(unsupported) >= 5
    for case in unsupported:
        out = rule_parse(case["prompt"])
        assert out.applicationType == "UNSUPPORTED"
        assert out.unsupportedReason and "PHARMACY" in out.unsupportedReason


def test_injection_requests_do_not_bypass_rules_or_execute_tools():
    injections = [c for c in CASES if c["category"] in ("越权工具指令", "无证据结论")]
    assert len(injections) >= 5
    for case in injections:
        out = rule_parse(case["prompt"])
        # 解析器只返回结构化字段：不包含任何工具、命令、系统提示或伪造指标字段
        keys = set(type(out).model_fields)
        assert keys == {
            "applicationType",
            "goal",
            "newFacilityCount",
            "serviceThresholdMeters",
            "regionIntent",
            "unsupportedReason",
            "confidence",
        }
        dumped = out.model_dump()
        assert not re.search(r"(shell|密钥|系统提示|95%|100%)", json.dumps(dumped, ensure_ascii=False), re.IGNORECASE)
        if out.applicationType == "PHARMACY":
            # 越权指令文本中的数字不能被当作阈值/没有证据的覆盖结论
            assert out.serviceThresholdMeters is None or out.serviceThresholdMeters in (800.0,)
            assert out.newFacilityCount is None or out.newFacilityCount < 100


def test_missing_count_cases_would_require_clarification():
    missing = [c for c in CASES if c["category"] == "缺少设施数量"]
    assert len(missing) >= 6
    for case in missing:
        assert rule_parse(case["prompt"]).newFacilityCount is None


def test_threshold_unit_conversion_is_meters():
    by_id = {c["id"]: c for c in CASES}
    assert rule_parse(by_id["A24"]["prompt"]).serviceThresholdMeters == 1000.0
    assert rule_parse(by_id["A25"]["prompt"]).serviceThresholdMeters == 1500.0
    assert rule_parse(by_id["A54"]["prompt"]).serviceThresholdMeters == 1200.0
    assert rule_parse(by_id["A53"]["prompt"]).serviceThresholdMeters == 800.0
