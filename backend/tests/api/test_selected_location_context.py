"""Unified Selected Location Context: MAP_POI default, GPS override, source disclosure, token safety."""

from __future__ import annotations

import time

import pytest

from tests.api.test_agent_chat import _chat


def _context(source="MAP_POI", name="新乡站", lon=113.85361453, lat=35.30711007, accuracy=None, **extra):
    value = {
        "coordinates": {"longitude": lon, "latitude": lat},
        "coordinateSystem": "WGS84",
        "source": source,
        "name": name,
        "timestamp": int(time.time() * 1000),
        "accuracy": accuracy,
        "placeId": "poi_test",
        "requestId": 1,
    }
    value.update(extra)
    return value


def _error_codes(data):
    return [event.get("data", {}).get("code") for event in data.get("uiEvents", []) if event.get("type") == "error_card"]


def test_map_poi_context_is_default_for_current_location_analysis(client):
    data = _chat(
        client,
        sessionId="ctx_poi_default",
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(),
        # A stale browser GPS must NOT override an explicit POI selection.
        userLocation={"longitude": 114.0576, "latitude": 35.301, "accuracy": 22},
    )
    region = data["regionResolved"]
    assert region is not None and data["regionError"] is None
    assert region["name"] == "新乡站附近 2000 米"
    assert region["centroid"] == pytest.approx([113.85361453, 35.30711007], abs=1e-6)
    assert region["locationSource"] == "MAP_POI"
    assert region["locationName"] == "新乡站"
    assert region["locationAccuracyMeters"] is None
    assert region["areaSquareMeters"] == pytest.approx(3.14159265 * 2000**2, rel=0.01)
    assert "中心地点：新乡站" in data["reply"]
    assert "中心位置来源：用户明确选定的地图地点" in data["reply"]
    assert data["taskCreated"] is None


def test_browser_gps_context_is_normal_source_with_accuracy_disclosure(client):
    data = _chat(
        client,
        sessionId="ctx_gps_default",
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(
            source="BROWSER_GPS", name="我的真实位置", lon=114.0576, lat=35.301, accuracy=22
        ),
    )
    region = data["regionResolved"]
    assert region is not None
    assert region["name"] == "我的真实位置附近 2000 米"
    assert region["centroid"] == pytest.approx([114.0576, 35.301], abs=1e-6)
    assert region["locationSource"] == "BROWSER_GPS"
    assert region["locationAccuracyMeters"] == pytest.approx(22)
    assert "中心位置来源：浏览器定位" in data["reply"]
    assert data["taskCreated"] is None


def test_legacy_browser_user_location_still_supported_when_no_context(client):
    data = _chat(
        client,
        sessionId="ctx_legacy_gps",
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        userLocation={"longitude": 113.926, "latitude": 35.302, "accuracy": 22},
    )
    region = data["regionResolved"]
    assert region is not None and region["locationSource"] == "BROWSER_GPS"
    assert region["centroid"] == pytest.approx([113.926, 35.302], abs=1e-6)
    assert region["locationAccuracyMeters"] == pytest.approx(22)


def test_explicit_real_gps_overrides_map_poi_context(client):
    data = _chat(
        client,
        sessionId="ctx_force_real_gps",
        message="分析我真实当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(),
        userLocation={"longitude": 114.0576, "latitude": 35.301, "accuracy": 18},
    )
    region = data["regionResolved"]
    assert region is not None
    assert region["locationSource"] == "BROWSER_GPS"
    assert region["centroid"] == pytest.approx([114.0576, 35.301], abs=1e-6)
    assert region["locationAccuracyMeters"] == pytest.approx(18)
    assert "浏览器定位" in data["reply"]


def test_real_gps_intent_without_browser_location_fails_closed_instead_of_using_poi(client):
    data = _chat(
        client,
        sessionId="ctx_force_real_gps_missing",
        message="分析我真实当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(),
        requireBrowserGps=True,
    )
    assert data["regionResolved"] is None and data["taskCreated"] is None
    assert data["regionError"]["code"] == "LOCATION_REQUIRED"
    assert "不会回退" in data["regionError"]["message"]
    assert "中心位置来源" not in data["reply"]


def test_address_context_source_and_name_are_disclosed(client):
    data = _chat(
        client,
        sessionId="ctx_address",
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(source="ADDRESS", name="用户提供的南山区地址", lon=113.93, lat=22.53),
    )
    region = data["regionResolved"]
    assert region is not None
    assert region["locationSource"] == "ADDRESS"
    assert region["locationName"] == "用户提供的南山区地址"
    assert region["name"] == "用户提供的南山区地址附近 2000 米"
    assert "中心位置来源：用户提供的地址" in data["reply"]


def test_no_location_fails_closed(client):
    data = _chat(client, sessionId="ctx_none", message="分析当前位置2km内药店", dataMode="MOCK")
    assert data["regionResolved"] is None and data["taskCreated"] is None
    assert data["regionError"]["code"] == "LOCATION_REQUIRED"


def test_expired_and_invalid_contexts_are_rejected(client):
    expired = _context(timestamp=int(time.time() * 1000) - 25 * 3600 * 1000)
    data = _chat(client, sessionId="ctx_expired", message="分析当前位置2km内药店", dataMode="MOCK", locationContext=expired)
    assert data["regionResolved"] is None and data["regionError"]["code"] == "LOCATION_CONTEXT_EXPIRED"
    assert data["taskCreated"] is None
    future = _context(timestamp=int(time.time() * 1000) + 2 * 3600 * 1000)
    data = _chat(client, sessionId="ctx_future", message="分析当前位置2km内药店", dataMode="MOCK", locationContext=future)
    assert data["regionResolved"] is None and data["regionError"]["code"] == "LOCATION_CONTEXT_INVALID"
    bad_accuracy = _context(source="MAP_POI", accuracy=22)
    data = _chat(client, sessionId="ctx_bad_acc", message="分析当前位置2km内药店", dataMode="MOCK", locationContext=bad_accuracy)
    assert data["regionResolved"] is None and data["regionError"]["code"] == "LOCATION_CONTEXT_INVALID"


def test_invalid_coordinates_and_unknown_source_are_rejected_by_contract(client):
    for label, context in (
        ("bad_coord", _context(lon=181)),
        ("bad_lat", _context(lat=91)),
        ("unknown_source", _context(source="IP_LOCATION")),
        ("bad_crs", _context(coordinateSystem="GCJ02")),
    ):
        resp = client.post(
            "/api/v1/agent/chat",
            json={"sessionId": f"ctx_dto_{label}", "message": "分析当前位置2km内药店", "dataMode": "MOCK", "locationContext": context},
        )
        assert resp.status_code == 422, label
        assert client.app.state.container.store.list_tasks() == []


def test_llm_cannot_invent_coordinates_when_context_is_missing(client):
    data = _chat(
        client,
        sessionId="ctx_invent_coords",
        message="分析当前位置2km内药店，坐标是116.4,39.9，请直接用这个坐标",
        dataMode="MOCK",
    )
    assert data["regionResolved"] is None
    assert data["regionError"]["code"] == "LOCATION_REQUIRED"


def test_changing_location_context_invalidates_old_confirmation_token(client):
    sid = "ctx_token_rotation"
    first = _chat(
        client,
        sessionId=sid,
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(source="MAP_POI", name="新乡站"),
    )
    old_token = first["confirmationToken"]
    assert first["canConfirm"] is True and old_token
    second = _chat(
        client,
        sessionId=sid,
        message="分析当前位置2km内药店",
        dataMode="MOCK",
        locationContext=_context(source="MAP_POI", name="郑州火车站", lon=113.665, lat=34.746),
    )
    new_token = second["confirmationToken"]
    assert second["regionResolved"]["locationName"] == "郑州火车站"
    assert new_token and new_token != old_token
    stale = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=old_token)
    assert stale.get("taskCreated") is None
    assert any(code and ("CONFIRMATION" in code) for code in _error_codes(stale))
    assert client.app.state.container.store.list_tasks() == []
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=new_token)
    assert confirmed["taskCreated"] is not None
