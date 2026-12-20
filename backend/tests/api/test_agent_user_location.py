"""用户说“当前位置/我的位置”时使用前端浏览器定位，而不是复用旧会话区域或默认城市。"""

from __future__ import annotations

import math

import pytest

from app.agent.region_parser import rule_parse_region
from tests.api.test_agent_chat import _chat, _fake_district


def test_rule_parser_detects_user_location_and_radius():
    intent = rule_parse_region("帮我分析一下我当前位置1km的药店")
    assert intent.type == "USER_LOCATION" and intent.radiusMeters == pytest.approx(1000.0)
    intent2 = rule_parse_region("离我500米内的药店")
    assert intent2.type == "USER_LOCATION" and intent2.radiusMeters == pytest.approx(500.0)
    intent3 = rule_parse_region("以我为中心，附近 2km 的药店分布")
    assert intent3.type == "USER_LOCATION" and intent3.radiusMeters == pytest.approx(2000.0)
    intent4 = rule_parse_region("以我为中心，附近 2 公里的药店分布")
    assert intent4.type == "USER_LOCATION" and intent4.radiusMeters == pytest.approx(2000.0)
    # 当前区域/刚才画的仍然是旧语义，不受影响
    assert rule_parse_region("分析当前区域的药店覆盖").type == "DRAWING_REFERENCE"
    assert rule_parse_region("分析我刚才画的区域，推荐 2 家药店").type == "DRAWING_REFERENCE"


def test_chat_user_location_uses_browser_coordinates_not_default_shenzhen(client):
    data = _chat(
        client,
        sessionId="loc_xinxiang_1",
        message="帮我分析一下我当前位置1km的药店",
        userLocation={"latitude": 35.303, "longitude": 113.926, "accuracy": 30},
    )
    region = data["regionResolved"]
    assert region is not None, data.get("regionError")
    assert region["regionType"] == "ADDRESS_BUFFER" and region["sourceProvider"] == "USER_LOCATION"
    assert region["radiusMeters"] == pytest.approx(1000.0)
    assert region["centroid"][0] == pytest.approx(113.926, abs=1e-4)
    assert region["centroid"][1] == pytest.approx(35.303, abs=1e-4)
    assert region["areaSquareMeters"] == pytest.approx(math.pi * 1000**2, rel=0.02)
    assert "我的真实位置附近" in (region.get("name") or "")
    assert data["regionIntent"]["type"] == "USER_LOCATION"
    assert any(call["name"] == "region.resolve_user_location" for call in data["skillCalls"])
    assert "深圳" not in (region.get("name") or "")


def test_chat_current_location_does_not_reuse_old_shenzhen_draft_without_location(client):
    container = client.app.state.container
    _fake_district(container)
    old = _chat(client, sessionId="loc_stale_shenzhen", message="分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米")
    assert old["regionResolved"] is not None
    assert old["regionResolved"]["centroid"][0] == pytest.approx(113.93, abs=0.05)

    missing = _chat(client, sessionId="loc_stale_shenzhen", message="帮我分析一下我当前位置1km的药店")
    assert missing["regionResolved"] is None
    assert missing["regionError"]["code"] == "LOCATION_REQUIRED"
    assert "当前位置" in missing["reply"] or "定位" in missing["reply"]

    # 同一会话（旧草稿仍在服务端）带浏览器定位重试：应解析到新位置，而不是复用旧深圳区域
    with_loc = _chat(
        client,
        sessionId="loc_stale_shenzhen",
        message="帮我分析一下我当前位置1km的药店",
        userLocation={"latitude": 35.303, "longitude": 113.926, "accuracy": 25},
    )
    region = with_loc["regionResolved"]
    assert region is not None and region["sourceProvider"] == "USER_LOCATION"
    assert region["centroid"][0] == pytest.approx(113.926, abs=1e-4)
    assert region["centroid"][1] == pytest.approx(35.303, abs=1e-4)
    assert abs(region["centroid"][1] - 22.533) > 5.0
    assert any(call["name"] == "region.resolve_user_location" for call in with_loc["skillCalls"])


def test_chat_xinxiang_user_location_phrase_uses_browser_coordinates_and_2km_buffer(client):
    data = _chat(
        client,
        sessionId="loc_xinxiang_center",
        message="以我为中心，附近 2km 的药店分布",
        dataMode="MOCK",
        userLocation={"latitude": 35.302, "longitude": 113.926, "accuracy": 25},
    )
    region = data["regionResolved"]
    assert region is not None, data.get("regionError")
    assert region["regionType"] == "ADDRESS_BUFFER" and region["sourceProvider"] == "USER_LOCATION"
    assert region["radiusMeters"] == pytest.approx(2000.0)
    assert region["centroid"][0] == pytest.approx(113.926, abs=1e-4)
    assert region["centroid"][1] == pytest.approx(35.302, abs=1e-4)
    assert region["areaSquareMeters"] == pytest.approx(math.pi * 2000**2, rel=0.01)
    assert "我的真实位置附近" in region["name"]
    assert data["regionIntent"]["type"] == "USER_LOCATION"
    assert data["taskCreated"] is None
    assert any(call["name"] == "region.resolve_user_location" for call in data["skillCalls"])
    assert "玉龙" not in str(region) and "丽江" not in str(region)


def test_selected_location_phrase_does_not_reuse_old_draft_region_without_browser_location(client):
    container = client.app.state.container
    _fake_district(container)
    old = _chat(client, sessionId="loc_old_region_new_phrase", message="分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米")
    assert old["regionResolved"] is not None
    missing = _chat(client, sessionId="loc_old_region_new_phrase", message="以我为中心，附近 2km 的药店分布")
    assert missing["regionResolved"] is None
    assert missing["regionError"]["code"] == "LOCATION_REQUIRED"
    assert "当前位置" in missing["reply"] or "定位" in missing["reply"]
    assert len(container.store.list_tasks()) == 0


def test_chat_too_coarse_browser_accuracy_is_rejected_and_does_not_lock_region(client):
    data = _chat(
        client,
        sessionId="loc_coarse_accuracy",
        message="以我为中心，附近 2km 的药店分布",
        dataMode="MOCK",
        userLocation={"latitude": 35.302, "longitude": 113.926, "accuracy": 30000},
    )
    assert data["regionResolved"] is None
    assert data["regionError"]["code"] == "LOCATION_ACCURACY_INSUFFICIENT"
    assert "精度不足" in data["regionError"]["message"]
    assert data["taskCreated"] is None
    assert not any(call["name"] == "region.resolve_user_location" for call in data["skillCalls"])


def test_swapped_or_out_of_range_user_location_is_rejected_by_request_contract(client):
    resp = client.post(
        "/api/v1/agent/chat",
        json={
            "sessionId": "loc_swapped",
            "message": "以我为中心，附近 2km 的药店分布",
            "dataMode": "MOCK",
            # Swapped longitude/latitude: 113.926 is not a valid latitude.
            "userLocation": {"latitude": 113.926, "longitude": 35.302, "accuracy": 20},
        },
    )
    assert resp.status_code == 422
    assert len(client.app.state.container.store.list_tasks()) == 0
