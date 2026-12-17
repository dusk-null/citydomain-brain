"""LLM 审计元数据、解析失败有限重试、任务后置校验与解释回退测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.agent.llm import (
    EXPLANATION_PROMPT_VERSION,
    PARSE_PROMPT_VERSION,
    ExplanationGenerator,
    RequestParser,
)
from app.agent.post_validation import validate_outputs
from app.agent.schemas import ParsedRequest
from tests.conftest import create_task, draw_region, make_settings, wait_task


class _StructuredStub:
    def __init__(self, owner: _LLMStub) -> None:
        self.owner = owner

    def invoke(self, messages: Any) -> dict[str, Any]:
        self.owner.calls += 1
        if self.owner.fail_first and self.owner.calls == 1:
            raise TimeoutError("simulated llm timeout")
        if self.owner.always_bad:
            return {
                "raw": SimpleNamespace(content="not a valid json", usage_metadata={"input_tokens": 7, "output_tokens": 2, "total_tokens": 9}),
                "parsed": None,
                "parsing_error": ValueError("invalid json"),
            }
        parsed = ParsedRequest(
            applicationType="PHARMACY",
            goal="COVERAGE_AND_SITING",
            newFacilityCount=2,
            serviceThresholdMeters=800.0,
        )
        return {
            "raw": SimpleNamespace(content='{"applicationType":"PHARMACY","newFacilityCount":2}', usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}),
            "parsed": parsed,
            "parsing_error": None,
        }


class _LLMStub:
    def __init__(self, *, fail_first: bool = False, always_bad: bool = False) -> None:
        self.calls = 0
        self.fail_first = fail_first
        self.always_bad = always_bad

    def with_structured_output(self, schema: Any, include_raw: bool = False) -> _StructuredStub:
        assert schema is ParsedRequest and include_raw is True
        return _StructuredStub(self)


def _parser_settings(**overrides: Any):
    return make_settings(
        deepseek_api_key="test-key",
        agent_llm_enabled=True,
        deepseek_model="fake-deepseek-chat",
        deepseek_seed=42,
        deepseek_parse_max_attempts=2,
        **overrides,
    )


def test_request_parser_records_audit_metadata_and_retries_once():
    settings = _parser_settings()
    parser = RequestParser(settings)
    stub = _LLMStub(fail_first=True)
    parser._build_llm = lambda: stub  # type: ignore[method-assign]
    outcome = parser.parse("分析药店覆盖，推荐 2 家，服务半径 800 米")
    assert outcome.source == "LLM"
    assert stub.calls == 2
    assert outcome.attempts == 2
    assert outcome.model == "fake-deepseek-chat"
    assert outcome.temperature == 0.0
    assert outcome.seed == 42
    assert outcome.prompt_version == PARSE_PROMPT_VERSION
    assert outcome.raw_output and "newFacilityCount" in outcome.raw_output
    assert outcome.token_usage == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert outcome.fallback_reason is None
    assert outcome.parsed.newFacilityCount == 2 and outcome.parsed.serviceThresholdMeters == 800.0


def test_request_parser_falls_back_after_invalid_json_retries_and_keeps_audit():
    settings = _parser_settings()
    parser = RequestParser(settings)
    stub = _LLMStub(always_bad=True)
    parser._build_llm = lambda: stub  # type: ignore[method-assign]
    outcome = parser.parse("分析药店覆盖，推荐 2 家，服务半径 800 米")
    assert outcome.source == "RULE_FALLBACK"
    assert stub.calls == 2 and outcome.attempts == 2
    assert outcome.model == "fake-deepseek-chat" and outcome.seed == 42
    assert outcome.prompt_version == PARSE_PROMPT_VERSION
    assert outcome.raw_output == "not a valid json"
    assert outcome.token_usage == {"input_tokens": 14, "output_tokens": 4, "total_tokens": 18}
    assert outcome.fallback_reason and "invalid json" in outcome.fallback_reason
    assert outcome.warning and "已回退为确定性规则解析" in outcome.warning
    # 回退结果仍可用（rule parser），没有伪装成 LLM 成功
    assert outcome.parsed.newFacilityCount == 2


def test_explanation_generator_records_audit_metadata():
    settings = make_settings(
        deepseek_api_key="test-key",
        agent_explanation_enabled=True,
        deepseek_model="fake-deepseek-chat",
        deepseek_seed=7,
    )
    explainer = ExplanationGenerator(settings)
    token_usage = {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}
    fake = SimpleNamespace(invoke=lambda messages: SimpleNamespace(content="这是基于结构化证据的测试解释。", usage_metadata=token_usage))
    explainer._build_llm = lambda: fake  # type: ignore[method-assign]
    evidence = {"metrics": {}, "parameters": {}, "dataMode": {}, "selectedCandidateIds": []}
    polished = explainer.polish(evidence, "模板摘要")
    assert polished["llmUsed"] is True and polished["validation"] == "PASSED_NUMBER_GROUNDING"
    audit = polished["audit"]
    assert audit["model"] == "fake-deepseek-chat" and audit["temperature"] == 0.1 and audit["seed"] == 7
    assert audit["promptVersion"] == EXPLANATION_PROMPT_VERSION
    assert audit["rawOutput"] == "这是基于结构化证据的测试解释。"
    assert audit["tokenUsage"] == token_usage and audit["attempts"] == 1
    assert audit["validation"] == "PASSED_NUMBER_GROUNDING"


def test_task_result_has_audit_log_post_validation_and_audit_endpoint(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="分析药店覆盖，推荐 2 家，服务半径 800 米", data_mode="MOCK")
    final = wait_task(client, tid)
    assert final["status"] == "COMPLETED", final.get("error")
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    post_validation = result["postValidation"]
    assert post_validation["version"] == "1.0.0"
    assert post_validation["passed"] is True and post_validation["fallbackApplied"] is False
    checks = {item["name"]: item["passed"] for item in post_validation["checks"]}
    assert checks == {"schema": True, "parameterSpecs": True, "numberGrounding": True, "referenceIds": True, "bannedClaims": True}

    audit = result["audit"]
    entries = audit["entries"]
    assert audit["count"] == len(entries) >= 5
    kinds = [entry["kind"] for entry in entries]
    # 阶段 15：任务图 Registry 调用在 LLM 审计之外追加 skill_call（spatial.normalize/environment.detect/
    # coverage.euclidean/optimization.solve_mclp（主解+What-if 多次）/explanation.compose）
    assert kinds[0] == "llm_parse"
    assert kinds[-2:] == ["llm_explanation", "deterministic_validation"]
    assert all(kind == "skill_call" for kind in kinds[1:-2])
    assert [entry["seq"] for entry in entries] == list(range(1, len(entries) + 1))

    parse_entry = entries[0]
    assert parse_entry["stage"] == "parse_intent"
    for field in ("source", "model", "temperature", "seed", "promptVersion", "rawOutput", "tokenUsage", "attempts", "validation", "parsedOutput"):
        assert field in parse_entry
    assert parse_entry["promptVersion"] == PARSE_PROMPT_VERSION
    assert parse_entry["source"] == "RULE" and parse_entry["attempts"] == 0 and parse_entry["model"] is None
    assert parse_entry["validation"]["status"] == "NOT_CALLED"

    skill_calls = [entry for entry in entries if entry["kind"] == "skill_call"]
    assert {entry["skill"] for entry in skill_calls} == {
        "map.locate_region",
        "spatial.normalize",
        "environment.detect",
        "coverage.euclidean",
        "optimization.solve_mclp",
        "explanation.compose",
    }
    for entry in skill_calls:
        assert entry["status"] == "SUCCESS" and entry["attempts"] >= 1 and entry["elapsedMs"] >= 0
        assert entry["skillVersion"] == "1.0.0" and isinstance(entry["outputKeys"], list)
        assert entry["validation"]["status"] == "SUCCESS" and entry["error"] is None
    assert any(entry["skill"] == "optimization.solve_mclp" for entry in skill_calls)
    assert next(entry for entry in skill_calls if entry["skill"] == "spatial.normalize")["stage"] == "normalize_spatial_data"

    explanation_entry = next(entry for entry in entries if entry["kind"] == "llm_explanation")
    assert explanation_entry["stage"] == "generate_explanation"
    assert explanation_entry["promptVersion"] == EXPLANATION_PROMPT_VERSION
    assert explanation_entry["validation"] == "TEMPLATE_ONLY" and explanation_entry["attempts"] == 0

    post_entry = entries[-1]
    assert post_entry["stage"] == "post_validate" and post_entry["promptVersion"] == "post_validate_v1.0.0"
    assert post_entry["validation"]["passed"] is True

    audit_resp = client.get(f"/api/v1/tasks/{tid}/audit")
    assert audit_resp.status_code == 200
    audit_data = audit_resp.json()["data"]
    assert audit_data["taskId"] == tid and audit_data["count"] == len(entries)
    assert audit_data["entries"] == entries
    assert client.get("/api/v1/tasks/task_missing/audit").status_code == 404


def test_post_validation_rejects_bad_explanation_and_falls_back_to_template(client, monkeypatch):
    rid = draw_region(client)
    bad_narration = "该地块已批准，可作为可建设地块，真实人口覆盖率 99%，推荐 cand_999。"
    monkeypatch.setattr(
        client.app.state.container.explainer,
        "polish",
        lambda evidence, summary: {
            "narration": bad_narration,
            "llmUsed": True,
            "validation": "PASSED_NUMBER_GROUNDING",
            "audit": {"source": "test", "rawOutput": bad_narration},
        },
    )
    tid = create_task(client, rid, prompt="分析药店覆盖，推荐 2 家，服务半径 800 米", data_mode="MOCK")
    final = wait_task(client, tid)
    assert final["status"] == "COMPLETED", final.get("error")
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    # 模板化解释：不包含伪造数字/未知 ID/正向禁用表述
    explanation = result["explanation"]
    assert explanation["llmUsed"] is False
    assert explanation["validation"] == "REJECTED_POST_VALIDATION"
    assert "后置校验未通过" in explanation["warning"]
    assert bad_narration != explanation["narration"]
    assert "cand_999" not in explanation["narration"] and "99%" not in explanation["narration"]
    assert "已批准" not in explanation["narration"]
    assert explanation["narration"] == explanation["summary"] == result["report"]["summary"]

    pv = result["postValidation"]
    assert pv["passed"] is False and pv["fallbackApplied"] is True
    checks = {item["name"]: item["passed"] for item in pv["checks"]}
    assert checks["schema"] is True and checks["parameterSpecs"] is True
    assert checks["numberGrounding"] is False and checks["referenceIds"] is False and checks["bannedClaims"] is False
    assert any("后置校验未通过，解释已回退" in warning for warning in final["warnings"])
    # 审计记录保留失败原因与回退动作
    audit = client.get(f"/api/v1/tasks/{tid}/audit").json()["data"]
    post_audit = next(entry for entry in reversed(audit["entries"]) if entry["kind"] == "deterministic_validation")
    assert post_audit["validation"]["fallbackApplied"] is True
    assert post_audit["validation"]["checks"] == pv["checks"]


def test_post_validation_pure_function_allows_negated_claims_but_flags_positive_claims(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="分析药店覆盖，推荐 2 家，服务半径 800 米", data_mode="MOCK")
    final = wait_task(client, tid)
    assert final["status"] == "COMPLETED", final.get("error")
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    evidence = result["evidence"]
    report = result["report"]
    strategy = client.app.state.container.applications.get("PHARMACY")

    safe = dict(result["explanation"])
    safe["narration"] = "候选点不等同于可建设地块，也不是真实人口覆盖率；需要实地踏勘。"
    check_safe = validate_outputs(evidence=evidence, report=report, explanation=safe, template_summary=report["summary"], strategy=strategy)
    assert check_safe["passed"] is True, check_safe["errors"]

    bad = dict(result["explanation"])
    bad["narration"] = "该候选点已批准，可作为可建设地块，真实人口覆盖率很高。"
    check_bad = validate_outputs(evidence=evidence, report=report, explanation=bad, template_summary=report["summary"], strategy=strategy)
    assert check_bad["passed"] is False
    assert any(error["check"] == "bannedClaims" for error in check_bad["errors"])

    bad_number = dict(result["explanation"])
    bad_number["narration"] = "需求代理覆盖率将提升 123.45 个百分点。"
    check_number = validate_outputs(evidence=evidence, report=report, explanation=bad_number, template_summary=report["summary"], strategy=strategy)
    assert check_number["passed"] is False
    assert next(item for item in check_number["checks"] if item["name"] == "numberGrounding")["passed"] is False
