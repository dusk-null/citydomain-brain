"""Missing radius is resolved first; AUTO optimization budget is never asked prematurely."""

from __future__ import annotations

import pytest

from tests.api.test_agent_chat import _fake_geocode
from tests.api.test_selected_location_context import _context
from tests.interaction.scenario_runner import ConversationScenario


def _unresolved_address_scenario(client, sid: str):
    s = ConversationScenario(client=client, session_id=sid)
    calls = _fake_geocode(s.container)
    first = s.chat("分析河南师范大学平原湖校区附近药店")
    return s, calls, first


def test_missing_address_radius_asks_for_radius_only_not_count(client):
    s, calls, first = _unresolved_address_scenario(client, "clarify_address_radius_only")
    assert first["regionResolved"] is None
    assert first["regionError"]["code"] == "REGION_RADIUS_REQUIRED"
    assert first["canConfirm"] is False and first["taskCreated"] is None
    assert first["clarifications"] == [] and first["needsClarification"] is False
    assert not any(item.get("parameterName") == "newFacilityCount" for item in first["clarifications"])
    assert "请补充分析范围半径" in first["reply"]
    assert "参数：" not in first["reply"] and "自动评估依据" not in first["reply"]
    assert len(first["reply"]) < 100
    assert "优化预算" not in first["reply"] and "推荐新增" not in first["reply"]
    assert calls == []
    assert first["regionIntent"]["type"] == "ADDRESS_BUFFER"
    assert first["regionIntent"]["address"] == "河南师范大学平原湖校区"
    assert s.draft()["regionIntent"]["address"] == "河南师范大学平原湖校区"
    assert len(s.tasks()) == 0


@pytest.mark.parametrize("followup", ["3公里", "附近3公里", "3km以内", "就3公里吧"])
def test_followup_radius_resolves_pending_address_buffer_then_auto_budget_without_clarification(client, followup):
    s, calls, _first = _unresolved_address_scenario(
        client, f"clarify_address_followup_{abs(hash(followup))}"
    )
    resolved = s.chat(followup)
    assert resolved["canConfirm"] is True and resolved["taskCreated"] is None
    assert resolved["regionError"] is None
    assert resolved["regionResolved"]["regionType"] == "ADDRESS_BUFFER"
    assert resolved["regionResolved"]["radiusMeters"] == pytest.approx(3000.0)
    assert resolved["regionResolved"]["areaSquareMeters"] == pytest.approx(28_274_333.0, rel=0.01)
    assert resolved["regionResolved"]["name"] == "河南师范大学平原湖校区附近 3000 米"
    # Follow-up radius belongs to the analysis boundary, not the pharmacy service threshold.
    assert resolved["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert resolved["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert resolved["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert resolved["parameters"]["newFacilityCount"]["effectiveValue"] >= 1
    assert resolved["clarifications"] == [] and resolved["needsClarification"] is False
    assert "优化预算" not in resolved["reply"] and "自动评估依据" not in resolved["reply"]
    assert len(calls) == 1 and calls[0][0] == "河南师范大学平原湖校区"
    assert s.server_token() and len(s.tasks()) == 0


def test_missing_current_location_radius_asks_radius_only_and_followup_resizes(client):
    s = ConversationScenario(client=client, session_id="clarify_current_location_radius_only")
    first = s.chat("分析当前位置附近药店", locationContext=_context(name="花园锦绣公馆"))
    assert first["regionError"]["code"] == "REGION_RADIUS_REQUIRED"
    assert first["clarifications"] == [] and first["needsClarification"] is False
    assert "优化预算" not in first["reply"] and "还需要补充" not in first["reply"]
    assert first["canConfirm"] is False and first["taskCreated"] is None
    resolved = s.chat("500米", locationContext=_context(name="花园锦绣公馆"))
    assert resolved["canConfirm"] is True and resolved["regionError"] is None
    assert resolved["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert resolved["regionResolved"]["locationName"] == "花园锦绣公馆"
    assert resolved["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert resolved["clarifications"] == []
    assert "优化预算" not in resolved["reply"]
    assert len(s.tasks()) == 0 and s.server_token()


@pytest.mark.parametrize("followup", ["服务半径1km", "服务半径 1 公里", "范围半径1km", "半径1公里"])
def test_service_radius_wording_in_pending_analysis_radius_question_answers_range_not_threshold(client, followup):
    """User replied “服务半径1km” to “还需要分析范围半径”: resolve the blocking range first."""
    s, calls, first = _unresolved_address_scenario(
        client, f"clarify_service_wording_as_range_{abs(hash(followup))}"
    )
    assert first["regionError"]["code"] == "REGION_RADIUS_REQUIRED"
    assert first["clarifications"] == []
    resolved = s.chat(followup)
    assert resolved["canConfirm"] is True and resolved["taskCreated"] is None
    assert resolved["regionError"] is None
    assert resolved["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert resolved["regionResolved"]["name"] == "河南师范大学平原湖校区附近 1000 米"
    # The wording was answered as the pending analysis-range question; pharmacy service
    # radius remains the safe industry default, not accidentally set to 1000m.
    assert resolved["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert resolved["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert resolved["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert resolved["clarifications"] == [] and resolved["needsClarification"] is False
    assert "分析范围半径" in resolved["reply"]
    assert len(calls) == 1 and calls[0][0] == "河南师范大学平原湖校区"
    assert len(s.tasks()) == 0 and s.server_token()
    # Once the region is resolved, explicit service-radius wording still edits the
    # pharmacy threshold only and does not rebuild the analysis boundary.
    region_id = resolved["regionResolved"]["regionId"]
    threshold = s.chat("服务半径800米")
    assert threshold["regionResolved"]["regionId"] == region_id
    assert threshold["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert threshold["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert threshold["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert threshold["canConfirm"] is True and threshold["taskCreated"] is None


def test_explicit_invalid_count_still_clarifies_even_when_radius_missing(client):
    """Suppression only hides the missing-count clarification derived from unavailable area."""
    s = ConversationScenario(client=client, session_id="clarify_invalid_count_kept")
    response = s.chat(
        "分析河南师范大学平原湖校区附近药店",
        context={"parameters": {"newFacilityCount": {"value": 99, "source": "USER_EXPLICIT"}}},
    )
    assert response["regionError"]["code"] == "REGION_RADIUS_REQUIRED"
    fields = [item.get("parameterName") for item in response["clarifications"]]
    assert "newFacilityCount" in fields
    assert any("显式输入不合法" in (item.get("question") or "") for item in response["clarifications"])
    assert response["canConfirm"] is False and len(s.tasks()) == 0
