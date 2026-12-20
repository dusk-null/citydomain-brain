"""Natural-language pure map location: deterministic intent, candidates, map event, no analysis task."""

from __future__ import annotations

import pytest

from app.agent.map_location_intent import MapLocationIntentOutput, validate_map_intent_output
from app.application.map_location_service import build_map_location_command, parse_map_location_command
from app.domain.map_location import MapLocationIntentDecision, PlaceCandidate
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84
from tests.api.test_agent_chat import _chat, _fake_district


def _events(data, event_type):
    return [event for event in data.get("uiEvents", []) if event.get("type") == event_type]


def _fake_search(calls):
    def search_places(keyword, *, city=None, limit=5):
        calls.append({"keyword": keyword, "city": city, "limit": limit})
        if keyword == "新乡火车站":
            return [
                PlaceCandidate("新乡站", "河南省新乡市卫滨区平原路1号新乡站", 113.859614, 35.306558, city="新乡市", district="卫滨区"),
                PlaceCandidate("新乡东站", "河南省新乡市红旗区站前一街新乡东站", 113.979042, 35.314281, city="新乡市", district="红旗区"),
            ]
        if keyword == "新乡站":
            return [
                PlaceCandidate("新乡站", "河南省新乡市卫滨区平原路1号新乡站", 113.859614, 35.306558, city="新乡市", district="卫滨区"),
                PlaceCandidate("新乡站(进站口)", "河南省新乡市卫滨区平原路1号", 113.859716, 35.306038, city="新乡市", district="卫滨区"),
            ]
        if keyword == "深圳市南山区":
            return [
                PlaceCandidate("南山区", "广东省深圳市南山区", 113.930478, 22.533191, city="深圳市", district="南山区", adcode="440305"),
                PlaceCandidate("深圳市南山区人民政府", "广东省深圳市南山区桃园路2号", 113.930478, 22.533191, city="深圳市", district="南山区"),
            ]
        if keyword == "万达广场":
            return [
                PlaceCandidate("万达广场", "北京市丰台区万达广场", 116.302675, 39.825025, city="北京市", district="丰台区"),
                PlaceCandidate("万达广场(五棵松店)", "北京市海淀区万达广场", 116.276687, 39.913528, city="北京市", district="海淀区"),
            ]
        return []

    return search_places


def test_map_location_command_parser_and_non_location_guard():
    assert parse_map_location_command("给我定位到新乡火车站").query == "新乡火车站"
    assert parse_map_location_command("定位到深圳市南山区").query == "深圳市南山区"
    nearby = parse_map_location_command("定位到附近的万达广场")
    assert nearby is not None and nearby.query == "万达广场" and nearby.relative is True
    # Analysis/facility search/mixed requests remain on the existing analysis path.
    assert parse_map_location_command("搜索新乡火车站附近的药店") is None
    assert parse_map_location_command("分析新乡火车站周边2公里的药店覆盖") is None
    assert parse_map_location_command("定位到新乡火车站，然后分析周边药店") is None
    current = parse_map_location_command("重新定位到当前位置")
    assert current is not None and current.user_current is True
    assert parse_map_location_command("定位到我的位置").user_current is True


def test_location_to_ambiguous_place_returns_choices_and_does_not_create_task(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(client, sessionId="map_ambig", message="给我定位到新乡火车站", dataMode="MOCK")
    assert data["supported"] is True and data["parseSource"] == "MAP_LOCATION"
    assert data["regionResolved"] is None and data["taskCreated"] is None
    assert data["parseSource"] != "ERROR" and "多个匹配地点" in data["reply"]
    choices = _events(data, "map_choice_required")
    assert len(choices) == 1 and choices[0]["data"]["operation"] == "MAP_CHOOSE_LOCATION"
    assert [item["locationName"] for item in choices[0]["data"]["candidates"]] == ["新乡站", "新乡东站"]
    assert not _events(data, "map_fly_to")
    assert container.store.list_tasks() == []
    assert calls[-1]["keyword"] == "新乡火车站"


def test_location_exact_admin_returns_wgs84_map_fly_event_without_creating_region_or_task(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.amap, "search_places", _fake_search([]))
    data = _chat(client, sessionId="map_admin", message="定位到深圳市南山区", dataMode="MOCK")
    assert data["supported"] is True and data["parseSource"] == "MAP_LOCATION"
    assert data["regionResolved"] is None and data["taskCreated"] is None
    events = _events(data, "map_fly_to")
    assert len(events) == 1
    payload = events[0]["data"]
    expected = gcj02_to_wgs84(113.930478, 22.533191)
    assert payload["operation"] == "MAP_FLY_TO"
    assert payload["locationName"] == "南山区"
    assert payload["longitude"] == pytest.approx(expected[0], abs=1e-6)
    assert payload["latitude"] == pytest.approx(expected[1], abs=1e-6)
    assert payload["coordinateSystem"] == "WGS84"
    assert payload["provider"] == "AMAP" and payload["dataSource"] == "AMAP_POI_TEXT"
    assert payload["zoom"] == 16.0
    assert container.store.list_tasks() == []


def test_location_exact_station_after_choice_moves_map_only(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(client, sessionId="map_station", message="定位到新乡站", dataMode="MOCK")
    events = _events(data, "map_fly_to")
    assert len(events) == 1 and events[0]["data"]["locationName"] == "新乡站"
    assert data["taskCreated"] is None and data["regionResolved"] is None
    assert container.store.list_tasks() == []
    assert calls[-1]["keyword"] == "新乡站"


def test_location_nearby_generic_place_is_ambiguous_not_wrong_city(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(client, sessionId="map_nearby", message="定位到附近的万达广场", dataMode="MOCK")
    assert data["supported"] is True and data["parseSource"] == "MAP_LOCATION"
    assert data["taskCreated"] is None and data["regionResolved"] is None
    assert _events(data, "map_choice_required") and not _events(data, "map_fly_to")
    assert calls[-1]["keyword"] == "万达广场" and calls[-1]["city"] is None
    assert "不会自动猜测" in data["reply"]


def test_map_location_preserves_existing_analysis_draft_and_confirmation_pending(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    monkeypatch.setattr(container.amap, "search_places", _fake_search([]))
    sid = "map_preserve_draft"
    draft = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert draft["canConfirm"] is True and draft["confirmationToken"]
    before = container.store.get_agent_session(sid)
    result = _chat(client, sessionId=sid, message="地图定位到新乡站", dataMode="MOCK")
    assert result["parseSource"] == "MAP_LOCATION" and _events(result, "map_fly_to")
    assert result["taskCreated"] is None and result["regionResolved"] is None
    after = container.store.get_agent_session(sid)
    assert after["draft"] == before["draft"]
    assert after["pendingConfirmation"] == before["pendingConfirmation"]
    assert after["pendingConfirmation"]["token"] == draft["confirmationToken"]
    assert container.store.list_tasks() == []


def test_map_location_user_current_uses_fresh_browser_coordinates(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(
        client,
        sessionId="map_user_current",
        message="重新定位到当前位置",
        dataMode="MOCK",
        userLocation={"latitude": 35.302, "longitude": 113.926, "accuracy": 22},
    )
    assert data["parseSource"] == "MAP_LOCATION" and data["supported"] is True
    assert data["regionResolved"] is None and data["taskCreated"] is None
    events = _events(data, "map_fly_to")
    assert len(events) == 1
    payload = events[0]["data"]
    assert payload["locationName"] == "我的真实位置"
    assert payload["longitude"] == pytest.approx(113.926) and payload["latitude"] == pytest.approx(35.302)
    assert payload["provider"] == "BROWSER_GEOLOCATION"
    assert payload["dataSource"] == "BROWSER_GEOLOCATION"
    assert payload["coordinateSystem"] == "WGS84"
    assert calls == []
    assert container.store.list_tasks() == []


def test_map_location_user_current_without_or_coarse_browser_location_is_rejected(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.amap, "search_places", _fake_search([]))
    missing = _chat(client, sessionId="map_user_current_missing", message="定位到当前位置", dataMode="MOCK")
    assert missing["supported"] is False and missing["parseSource"] == "ERROR"
    assert "浏览器定位" in missing["reply"] and missing["taskCreated"] is None
    coarse = _chat(
        client,
        sessionId="map_user_current_coarse",
        message="定位到当前位置",
        dataMode="MOCK",
        userLocation={"latitude": 35.302, "longitude": 113.926, "accuracy": 30000},
    )
    assert coarse["supported"] is False and coarse["taskCreated"] is None
    assert "精度不足" in coarse["reply"]


@pytest.mark.parametrize(
    "message",
    [
        "地图定位到新乡站",
        "地图上定位新乡站",
        "帮我在地图上找到新乡站",
        "把地图移动到新乡站",
        "地图跳转到新乡站",
        "将地图中心移动到新乡站",
        "地图显示新乡站",
        "带我看看新乡站的位置",
        "定位到新乡站",
        "新乡站在哪里？",
    ],
)
def test_required_natural_language_map_location_expressions_hit_real_api_map_fly(client, monkeypatch, message):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(client, sessionId=f"map_phrase_{abs(hash(message))}", message=message, dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION"
    assert data["supported"] is True
    assert data["taskCreated"] is None
    assert data["regionResolved"] is None
    events = _events(data, "map_fly_to")
    assert len(events) == 1
    assert events[0]["data"]["locationName"] == "新乡站"
    assert events[0]["data"]["operation"] == "MAP_FLY_TO"
    assert calls[-1]["keyword"] == "新乡站"
    assert container.store.list_tasks() == []


def test_fire_new_xiang_station_phrase_remains_ambiguous_choice(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.amap, "search_places", _fake_search([]))
    data = _chat(client, sessionId="map_regression_ambiguous_station", message="给我定位到新乡火车站", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION" and data["taskCreated"] is None
    assert _events(data, "map_choice_required") and not _events(data, "map_fly_to")


def test_map_location_rules_do_not_steal_analysis_facility_search_or_chat():
    for message in (
        "搜索新乡站附近的药店",
        "分析新乡站周边2公里药店覆盖",
        "定位新乡站，然后分析周边药店",
    ):
        assert parse_map_location_command(message) is None, message
    for message in ("你好", "你能做什么", "地图定位能力是什么"):
        assert parse_map_location_command(message) is None, message
    assert build_map_location_command("新乡站的位置").query == "新乡站"
    assert build_map_location_command("我的位置").user_current is True


def test_restricted_llm_intent_validation_only_accepts_verbatim_location_query():
    message = "地图定位到新乡站"
    valid = MapLocationIntentOutput(intent="MAP_LOCATION", locationQuery="新乡站")
    decision = validate_map_intent_output(valid, message)
    assert decision.intent == "MAP_LOCATION" and decision.query == "新乡站"
    invented = MapLocationIntentOutput(intent="MAP_LOCATION", locationQuery="上海市")
    assert validate_map_intent_output(invented, message).intent == "OTHER"
    analysis = MapLocationIntentOutput(intent="SPATIAL_ANALYSIS", locationQuery="新乡站")
    assert validate_map_intent_output(analysis, message).intent == "SPATIAL_ANALYSIS"
    empty = MapLocationIntentOutput(intent="MAP_LOCATION", locationQuery="")
    assert validate_map_intent_output(empty, message).intent == "OTHER"


class _FakeMapIntentClassifier:
    available = True

    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    def classify(self, message):
        self.calls.append(message)
        return self.decision


def test_restricted_llm_fallback_can_route_to_existing_map_location_service(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    fake = _FakeMapIntentClassifier(MapLocationIntentDecision(intent="MAP_LOCATION", query="新乡站"))
    monkeypatch.setattr(container.agent_chat, "map_location_intent", fake)
    message = "能在地图上帮我定一下新乡站"
    assert parse_map_location_command(message) is None
    data = _chat(client, sessionId="map_llm_fallback_ok", message=message, dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION"
    assert _events(data, "map_fly_to") and data["taskCreated"] is None
    assert fake.calls == [message]


def test_rule_miss_without_reliable_llm_classification_gives_guidance_not_no_capability(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    monkeypatch.setattr(container.agent_chat, "map_location_intent", None)
    message = "能在地图上帮我定一下新乡站"
    assert parse_map_location_command(message) is None
    data = _chat(client, sessionId="map_llm_fallback_guidance", message=message, dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION_GUIDANCE"
    assert data["taskCreated"] is None and data["regionResolved"] is None
    assert "我可以进行地图定位" in data["reply"]
    assert "没有地图定位" not in data["reply"] and "没法直接" not in data["reply"]
    assert not _events(data, "map_fly_to") and calls == []


@pytest.mark.parametrize(
    "message",
    [
        "将当前位置改成新乡站",
        "把当前位置设置为新乡站",
        "将分析位置切换到新乡站",
        "把当前选定地点改为新乡站",
        "当前分析中心改为新乡站",
        "以后以新乡站为当前位置",
        "当前位置换成新乡站",
        "地图中心改到新乡站",
    ],
)
def test_position_change_expressions_use_real_api_and_update_flow_without_task(client, monkeypatch, message):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    data = _chat(client, sessionId=f"map_reassign_{abs(hash(message))}", message=message, dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION", data.get("reply")
    assert data["supported"] is True and data["taskCreated"] is None and data["regionResolved"] is None
    events = _events(data, "map_fly_to")
    assert len(events) == 1 and events[0]["data"]["locationName"] == "新乡站"
    assert events[0]["data"]["locationSource"] == "MAP_POI"
    assert calls[-1]["keyword"] == "新乡站"
    assert container.store.list_tasks() == []


@pytest.mark.parametrize("place", ["新乡站", "郑州大学第一附属医院", "新乡万达广场", "人民公园", "深圳市南山区", "河南省新乡市红旗区平原路1号"])
@pytest.mark.parametrize(
    "template",
    ["定位到{place}", "将当前位置改成{place}", "把分析中心切换到{place}", "地图中心设置为{place}", "以后以{place}为分析中心"],
)
def test_generalized_position_change_place_and_expression_matrix(place, template):
    message = template.format(place=place)
    command = parse_map_location_command(message)
    assert command is not None, message
    assert command.query == place and command.user_current is False, (message, command)


def test_position_change_ambiguous_and_not_found_do_not_emit_map_fly(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    ambiguous = _chat(client, sessionId="map_reassign_ambiguous", message="将当前位置改成新乡火车站", dataMode="MOCK")
    assert ambiguous["parseSource"] == "MAP_LOCATION" and ambiguous["taskCreated"] is None
    assert _events(ambiguous, "map_choice_required") and not _events(ambiguous, "map_fly_to")
    not_found = _chat(client, sessionId="map_reassign_not_found", message="将当前位置改成不存在的地点zzzz", dataMode="MOCK")
    assert not_found["regionResolved"] is None and not_found["taskCreated"] is None
    assert not _events(not_found, "map_fly_to")
    assert "没有找到" in not_found["reply"] or "地图定位" in not_found["reply"]


def test_llm_classifier_allows_browser_gps_and_analysis_but_map_location_needs_verbatim_place():
    browser = MapLocationIntentOutput(intent="BROWSER_GPS", locationQuery="")
    assert validate_map_intent_output(browser, "重新定位我").intent == "BROWSER_GPS"
    analysis = MapLocationIntentOutput(intent="ANALYSIS", locationQuery="")
    assert validate_map_intent_output(analysis, "分析当前位置附近药店").intent == "ANALYSIS"
    invented = MapLocationIntentOutput(intent="MAP_LOCATION", locationQuery="郑州站")
    assert validate_map_intent_output(invented, "将当前位置改成新乡站").intent == "OTHER"


def test_restricted_llm_fallback_supports_generic_position_change_phrasing(client, monkeypatch):
    container = client.app.state.container
    calls = []
    monkeypatch.setattr(container.amap, "search_places", _fake_search(calls))
    fake = _FakeMapIntentClassifier(MapLocationIntentDecision(intent="MAP_LOCATION", query="新乡站"))
    monkeypatch.setattr(container.agent_chat, "map_location_intent", fake)
    message = "把默认中心换到新乡站"
    assert parse_map_location_command(message) is None
    data = _chat(client, sessionId="map_llm_reassign_fallback", message=message, dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION" and _events(data, "map_fly_to")
    assert fake.calls == [message]


def test_analysis_and_real_gps_phrases_are_not_position_change_commands():
    assert parse_map_location_command("分析当前位置2km内药店") is None
    assert parse_map_location_command("统计当前选定地点周边2km设施") is None
    assert parse_map_location_command("分析我真实当前位置2km内药店") is None
    assert parse_map_location_command("以我为中心，附近2km的药店分布") is None
    real_gps = parse_map_location_command("重新定位我")
    assert real_gps is not None and real_gps.user_current is True
    assert parse_map_location_command("将当前位置改成新乡站，然后分析周边药店") is None
