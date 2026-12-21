"""Regression for real user report: “分析1km以内…” must mean a 1km analysis buffer,
not an old/default 2km buffer + a 1km pharmacy service threshold."""

from __future__ import annotations

import pytest

from tests.api.test_selected_location_context import _context
from tests.interaction.scenario_runner import ConversationScenario, event_data


def test_bare_implicit_range_uses_selected_location_with_1km_buffer(client):
    s = ConversationScenario(client=client, session_id="implicit_range_selected_location")
    response = s.chat("分析1km以内的药店分布", locationContext=_context(name="张雷村民委员会"))
    assert response["parseSource"] == "RULE" and response["canConfirm"] is True
    assert response["taskCreated"] is None
    region = response["regionResolved"]
    assert region["radiusMeters"] == pytest.approx(1000.0)
    assert region["locationName"] == "张雷村民委员会" and region["locationSource"] == "MAP_POI"
    assert region["areaSquareMeters"] == pytest.approx(3_140_331.16, abs=100.0)
    assert response["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert "附近 1000 米" in response["reply"]
    assert "附近 2000 米" not in response["reply"]
    assert s.draft()["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert len(s.tasks()) == 0


def test_1km_analysis_prompt_replaces_old_2km_draft_instead_of_reusing_it(client):
    s = ConversationScenario(client=client, session_id="implicit_range_replaces_old")
    old = s.prepare_region_buffer(2000.0, context=_context(name="旧的中心"))
    old_region_id = old["regionResolved"]["regionId"]
    old_token = old["confirmationToken"]
    response = s.chat("分析1km以内的药店分布", locationContext=_context(name="张雷村民委员会"))
    assert response["canConfirm"] is True and response["taskCreated"] is None
    new_region = response["regionResolved"]
    assert new_region["regionId"] != old_region_id
    assert new_region["radiusMeters"] == pytest.approx(1000.0)
    assert new_region["locationName"] == "张雷村民委员会"
    assert new_region["areaSquareMeters"] < old["regionResolved"]["areaSquareMeters"] / 3
    assert response["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert response["confirmationToken"] != old_token
    assert s.draft()["regionId"] == new_region["regionId"]
    assert len(s.tasks()) == 0


@pytest.mark.parametrize("message", ["我说的不是1km吗", "不是1km吗", "我是说1km", "我指的是1km"])
def test_corrective_distance_followup_resizes_analysis_range_not_service_threshold(client, message):
    s = ConversationScenario(client=client, session_id=f"implicit_range_correction_{abs(hash(message))}")
    old = s.prepare_region_buffer(2000.0)
    old_token = old["confirmationToken"]
    corrected = s.chat(message)
    assert corrected["parseSource"] == "DRAFT_UPDATE" and corrected["canConfirm"] is True
    assert corrected["taskCreated"] is None
    region = corrected["regionResolved"]
    assert region["radiusMeters"] == pytest.approx(1000.0)
    assert region["regionId"] != old["regionResolved"]["regionId"]
    assert region["areaSquareMeters"] == pytest.approx(3_140_331.16, abs=100.0)
    # The user was correcting the analysis range; the pharmacy threshold stays default 800m.
    assert corrected["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert corrected["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert corrected["confirmationToken"] and corrected["confirmationToken"] != old_token
    assert s.draft()["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert len(s.tasks()) == 0
    stale = s.confirm(old_token)
    assert stale["taskCreated"] is None
    assert any(str(item.get("code") or "").startswith("CONFIRMATION_") for item in event_data(stale, "error_card"))


def test_implicit_range_and_explicit_service_threshold_can_coexist(client):
    s = ConversationScenario(client=client, session_id="implicit_range_plus_service_threshold")
    response = s.chat(
        "分析1km以内的药店分布，服务半径500米",
        locationContext=_context(name="选定中心"),
    )
    assert response["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert response["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(500.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert response["canConfirm"] is True and response["taskCreated"] is None
    assert len(s.tasks()) == 0
