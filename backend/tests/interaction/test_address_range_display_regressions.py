"""Regression for “分析…锦绣花园1km的药店”: the 100m fragment is a provider door
address, not the analysis radius; titles/labels must make range vs service radius clear."""

from __future__ import annotations

import pytest

from app.domain.parsing import has_explicit_service_radius
from app.providers.amap.client import GeocodeResult
from tests.interaction.scenario_runner import ConversationScenario, task_count


def _fake_geocode(container):
    calls = []

    def fake(address, city=None):
        calls.append((address, city))
        return GeocodeResult(
            longitude=113.802001,
            latitude=35.302001,
            coordinateSystem="GCJ02",
            formattedAddress="河南省新乡市辉县市花园锦绣公馆东门南100米锦绣公馆樊文花",
            provider="AMAP",
            adcode="410782",
            city="新乡市",
            district="辉县市",
            level="兴趣点",
        )

    container.amap.geocode = fake
    return calls


def test_address_range_title_uses_user_address_not_provider_door_distance(client):
    s = ConversationScenario(client=client, session_id="address_range_display")
    calls = _fake_geocode(s.container)
    response = s.chat("分析晴川锦绣花园1km的药店", dataMode="MOCK")
    region = response["regionResolved"]
    assert response["parseSource"] == "RULE" and response["canConfirm"] is True
    assert response["taskCreated"] is None and task_count(s.container) == 0
    assert calls == [("晴川锦绣花园", None)]
    assert response["regionIntent"]["type"] == "ADDRESS_BUFFER"
    assert response["regionIntent"]["address"] == "晴川锦绣花园"
    assert response["regionIntent"]["radiusMeters"] == pytest.approx(1000.0)
    assert region["regionType"] == "ADDRESS_BUFFER"
    assert region["radiusMeters"] == pytest.approx(1000.0)
    assert region["areaSquareMeters"] == pytest.approx(3_140_331.16, abs=100.0)
    # The user address is the title; the provider's door-distance string is preserved only
    # as a separate, explicitly labelled provider address.
    assert region["name"] == "晴川锦绣花园附近 1000 米"
    assert region["formattedAddress"] == "河南省新乡市辉县市花园锦绣公馆东门南100米锦绣公馆樊文花"
    assert "分析范围半径 1000 米" in response["reply"]
    assert "高德解析地址：" in response["reply"] and "东门南100米" in response["reply"]
    assert "地址 + 半径" not in response["reply"]
    # The bare "1km" belongs to the analysis buffer; pharmacy service threshold stays default.
    assert response["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(800.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    # Internal AUTO budget/rationale must not appear as a pre-analysis recommendation.
    assert "初始优化预算" not in response["reply"]
    assert "推荐新增药店" not in response["reply"]
    assert "自动评估依据" not in response["reply"]


def test_provider_address_with_100m_door_distance_does_not_change_numeric_radius(client):
    s = ConversationScenario(client=client, session_id="address_range_door_distance")
    _fake_geocode(s.container)
    response = s.chat("分析晴川锦绣花园1km的药店", dataMode="MOCK")
    region = response["regionResolved"]
    assert region["radiusMeters"] == 1000.0
    assert region["radiusMeters"] != 100.0
    assert "东门南100米" in region["formattedAddress"]
    assert "东门南100米" not in region["name"]
    assert "分析范围半径 1000 米" in response["reply"]
    assert "服务中心" not in response["reply"]


def test_explicit_service_radius_keywords_are_preserved_when_both_radii_present(client):
    s = ConversationScenario(client=client, session_id="address_range_two_radii")
    _fake_geocode(s.container)
    response = s.chat("分析晴川锦绣花园1km的药店，服务半径500米", dataMode="MOCK")
    assert response["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert response["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(500.0)
    assert response["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert "分析范围半径 1000 米" in response["reply"]
    assert response["taskCreated"] is None


def test_service_threshold_requires_explicit_radius_wording():
    for text in ("服务半径800米", "覆盖半径1000米", "把半径改成1000米", "阈值800"):
        assert has_explicit_service_radius(text) is True
    for text in ("分析晴川锦绣花园1km的药店", "分析1km以内药店"):
        assert has_explicit_service_radius(text) is False
