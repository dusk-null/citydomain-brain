"""服务半径 vs 分析范围半径文案消歧测试。"""

from __future__ import annotations

import pytest

from tests.api.test_selected_location_context import _context
from tests.interaction.scenario_runner import ConversationScenario


def test_implicit_range_gets_explicit_radius_semantics_note(client):
    s = ConversationScenario(client=client, session_id="radius_semantics_implicit")
    response = s.chat("分析当前位置的500米以内的药店分布", locationContext=_context(name="花园锦绣公馆"))
    reply = response["reply"]
    assert response["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert "附近 500 米" in reply and "分析范围半径" in reply
    assert "不是药店服务半径" not in reply
    assert "半径说明" in reply and "行业默认值 800 米" in reply
    assert "服务半径 800 米" in reply
    assert "推荐新增药店" not in reply and "自动评估依据" not in reply


def test_explicit_service_radius_has_no_default_radius_note(client):
    s = ConversationScenario(client=client, session_id="radius_semantics_explicit")
    response = s.chat(
        "分析当前位置的500米以内的药店分布，服务半径500米",
        locationContext=_context(name="花园锦绣公馆"),
    )
    reply = response["reply"]
    assert response["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert "分析范围半径" in reply and "不是药店服务半径" not in reply
    assert "半径说明" not in reply
    assert "行业默认值 800 米" not in reply
