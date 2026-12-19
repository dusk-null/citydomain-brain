"""第四阶段：共享解析/治理/格式化与 Skill/会话边界的回归测试。"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from app.agent.skills.base import SkillDefinition
from app.agent.skills.registry import SkillRegistry
from app.agent.tool_loop import AgentToolLoop
from app.agent.tool_schemas import SYSTEM_PROMPT, NoArgs, RunAnalysisArgs
from app.application.agent_parameter_governance import ParameterGovernanceService, validate_governed_parameters
from app.application.agent_request_parsing import RequestParsingService
from app.applications.pharmacy.strategy import PharmacyStrategy
from app.domain.parsing import ParsedRequest, RegionIntent
from app.infrastructure.container import Container
from tests.conftest import make_settings


def _outcome(parsed: ParsedRequest, **updates):
    values = dict(
        parsed=parsed,
        source="LLM",
        warning=None,
        model="deepseek-test",
        temperature=0.0,
        seed=42,
        prompt_version="test_v1",
        raw_output='{"ok": true}',
        token_usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        attempts=1,
        fallback_reason=None,
    )
    values.update(updates)
    return SimpleNamespace(**values)


class _FakeParser:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def parse(self, prompt, application_type="PHARMACY"):
        self.calls.append((prompt, application_type))
        return self.outcome


def test_request_parsing_service_returns_structured_parse_audit_and_token_usage():
    parsed = ParsedRequest(
        applicationType="PHARMACY",
        goal="COVERAGE_AND_SITING",
        newFacilityCount=2,
        serviceThresholdMeters=800,
        regionIntent=RegionIntent(type="ADMINISTRATIVE", name="南山区", city="深圳市", level="DISTRICT"),
        confidence=0.91,
    )
    fake = _FakeParser(_outcome(parsed, warning="rule fallback notice", fallback_reason="LLM_TIMEOUT"))
    result = RequestParsingService(fake).parse("  分析南山区药店，推荐2家，800米  ", "PHARMACY")
    assert fake.calls == [("分析南山区药店，推荐2家，800米", "PHARMACY")]
    assert result.parsed is parsed and result.parsed.goal == "COVERAGE_AND_SITING"
    assert result.parsed_intent["regionIntent"]["name"] == "南山区"
    assert result.parse_source == "LLM" and result.parse_warning == "rule fallback notice"
    assert result.token_usage["total_tokens"] == 15
    assert result.llm_audit["tokenUsage"]["total_tokens"] == 15
    assert result.llm_audit["fallbackReason"] == "LLM_TIMEOUT"
    assert result.llm_audit["parsedOutput"]["newFacilityCount"] == 2
    assert result.warnings == ("rule fallback notice",)
    assert result.supported is True


def test_request_parsing_service_marks_unsupported_application_structurally():
    parsed = ParsedRequest(applicationType="UNSUPPORTED", unsupportedReason="仅支持药店")
    result = RequestParsingService(_FakeParser(_outcome(parsed))).parse("分析一家医院", "PHARMACY")
    assert result.supported is False
    assert result.unsupported_reason == "仅支持药店"
    assert result.parsed.applicationType == "UNSUPPORTED"


def test_parameter_governance_preserves_source_priority_and_defaults():
    strategy = PharmacyStrategy()
    governance = ParameterGovernanceService()
    explicit_inputs, parsed_inputs, auto_inputs = governance.build_inputs(
        strategy,
        context_parameters={
            "newFacilityCount": {"value": 5, "source": "USER_EXPLICIT"},
            "serviceThresholdMeters": {"value": 900, "source": "USER_EXPLICIT"},
        },
        new_parsed={"newFacilityCount": 2},
    )
    # 当前轮新解析的明确数量覆盖上一轮草稿上下文（Conversation 既有编辑契约）。
    assert explicit_inputs == {"serviceThresholdMeters": 900}
    assert parsed_inputs == {"newFacilityCount": 2}
    governed = governance.resolve_parameters(
        strategy,
        explicit={"newFacilityCount": 5},
        parsed={"serviceThresholdMeters": 800},
        auto={},
        auto_estimate_count=False,
        explicit_errors_as_clarifications=True,
    )
    assert governed.parameters["newFacilityCount"]["source"] == "USER_EXPLICIT"
    assert governed.parameters["newFacilityCount"]["effectiveValue"] == 5
    assert governed.parameters["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert governed.parameters["serviceThresholdMeters"]["effectiveValue"] == 800
    assert governed.awaiting_clarification is False
    assert governed.auto_start_requested is False
    assert governed.parameter_models["newFacilityCount"].value == 5


def test_parameter_governance_bare_count_auto_estimate_and_missing_clarification():
    strategy = PharmacyStrategy()
    governance = ParameterGovernanceService()
    parsed = ParsedRequest(applicationType="PHARMACY", goal="COVERAGE_AND_SITING")
    assert governance.extract_new_parameters(strategy, parsed, prompt="  两家吧  ") == {"newFacilityCount": 2}
    assert governance.extract_new_parameters(strategy, parsed, prompt="分析南山区") == {}

    missing = governance.resolve_parameters(
        strategy,
        explicit={},
        parsed={},
        auto={},
        auto_estimate_count=False,
        explicit_errors_as_clarifications=True,
    )
    assert missing.awaiting_clarification is True
    assert any(item["parameterName"] == "newFacilityCount" for item in missing.clarifications)
    assert "newFacilityCount" not in missing.parameters or missing.parameters["newFacilityCount"].get("effectiveValue") is None

    estimated = governance.resolve_parameters(
        strategy,
        explicit={},
        parsed={},
        auto={},
        region_area_square_meters=12_000_000,
        auto_estimate_count=True,
        explicit_errors_as_clarifications=True,
    )
    count = estimated.parameters["newFacilityCount"]
    assert count["source"] == "AUTO_ESTIMATED" and count["effectiveValue"] >= 1
    assert count["autoRule"] == "AREA_QUOTA_V1"
    assert not any(item["parameterName"] == "newFacilityCount" for item in estimated.clarifications)

    invalid = governance.resolve_parameters(
        strategy,
        explicit={"newFacilityCount": 99},
        parsed={},
        auto={},
        auto_estimate_count=False,
        explicit_errors_as_clarifications=True,
    )
    assert "newFacilityCount" in invalid.explicit_errors
    assert any(item["parameterName"] == "newFacilityCount" and "不合法" in item["question"] for item in invalid.clarifications)


def test_parameter_validation_is_shared_and_can_require_all_specs():
    strategy = PharmacyStrategy()
    governance = ParameterGovernanceService()
    governed = governance.resolve_parameters(
        strategy,
        explicit={},
        parsed={},
        auto={},
        auto_estimate_count=False,
        explicit_errors_as_clarifications=True,
    )
    # Conversation 语义：只检查已生成条目；Workflow 语义：规格中所有参数都必须有效。
    assert validate_governed_parameters(strategy, governed.parameters, require_all=False) == {}
    required = validate_governed_parameters(strategy, governed.parameters, require_all=True)
    assert "newFacilityCount" in required
    assert all(
        item.get("validationStatus") == "VALID" and item.get("effectiveValue") is not None
        for name, item in governed.parameters.items()
        if name not in required
    )
    assert governance.resolve_parameters(
        strategy, explicit={"newFacilityCount": 2}, parsed={"serviceThresholdMeters": 800}, auto={}, auto_estimate_count=False
    ).validation_errors(strategy, require_all=True) == {}


def test_shared_services_are_injected_once_into_both_agent_workflows_and_legacy_parse():
    container = Container(make_settings(database_url="memory", data_mode="MOCK"))
    try:
        assert container.agent_parse.request_parsing is container.request_parsing
        assert container.agent_parse.parameter_governance is container.parameter_governance
        assert container.conversation_nodes.request_parsing is container.request_parsing
        assert container.conversation_nodes.parameter_governance is container.parameter_governance
        assert container.analysis_workflow.nodes.request_parsing is container.request_parsing
        assert container.analysis_workflow.nodes.parameter_governance is container.parameter_governance
        assert container.request_parsing.parser is container.parser
        assert container.agent_chat.sessions.session_store is container.store
        assert container.agent_session.session_store is container.store
        assert "startedAt" not in container.request_parsing.__dict__
        assert container.skills.get("task.create_analysis").effect == "write"
        assert container.skills.get("region.resolve_administrative").effect == "prepare"
        assert container.skills.get("map.locate_region").effect == "read"
    finally:
        container.shutdown()


def test_skills_use_explicit_services_context_and_expose_effect():
    assert "services" in inspect.signature(SkillRegistry.execute).parameters
    assert "container" not in inspect.signature(SkillRegistry.execute).parameters
    definition = SkillDefinition(
        name="test.read",
        version="1.0.0",
        title="test",
        description="test",
        input_model=NoArgs,
        output_model=NoArgs,
        handler=lambda payload, services: NoArgs(),  # type: ignore[arg-type,return-value]
    )
    assert definition.describe()["effect"] == "read"
    registry = SkillRegistry()
    registry.register(definition)
    result = registry.execute("test.read", {}, services=object())  # type: ignore[arg-type]
    assert result.success is True


def test_legacy_parse_draft_and_chat_shared_session_store_are_same_state(client):
    response = client.post(
        "/api/v1/agent/parse",
        json={"sessionId": "s_phase4_shared", "userPrompt": "分析药店覆盖"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    container = client.app.state.container
    assert not hasattr(container.agent_parse, "_drafts")
    sessions = container.store.get_agent_session("s_phase4_shared")
    assert sessions["draft"] == data["draft"]
    assert sessions["draft"]["regionIntent"] == data["draft"]["regionIntent"]
    assert sessions["draft"]["parameters"] == data["draft"]["parameters"]
    # 主对话 Agent 使用同一 session service/store，而不是第二套内存草稿。
    assert container.agent_chat.sessions is container.agent_session
    assert container.agent_session.get_draft("s_phase4_shared") == data["draft"]


def test_tool_protocol_schemas_are_structured_and_validate_bounds():
    parsed = RunAnalysisArgs(region_id="region_123", reason="已解析区域")
    assert parsed.region_id == "region_123"
    assert NoArgs().model_dump() == {}
    assert "analysis_run_workflow" in SYSTEM_PROMPT
    assert inspect.signature(AgentToolLoop.run).parameters["prompt"].annotation in ("str", str)
