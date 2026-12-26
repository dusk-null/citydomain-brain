"""Drawn-region confirmation must keep the exact same region through task creation/result."""

from __future__ import annotations

import pytest

from tests.api.test_agent_chat import _chat
from tests.conftest import make_client, make_settings, wait_task


def test_gcj02_drawn_region_survives_chat_confirm_and_task_result_unchanged():
    gj = [
        [114.060, 35.300],
        [114.072, 35.300],
        [114.072, 35.309],
        [114.060, 35.309],
    ]
    with make_client(make_settings()) as client:
        drawn_resp = client.post(
            "/api/v1/regions/drawing",
            json={"geometry": {"type": "Polygon", "coordinates": [[*gj, gj[0]]]}, "coordinateSystem": "GCJ02"},
        )
        assert drawn_resp.status_code == 200, drawn_resp.text
        drawn = drawn_resp.json()["data"]
        rid = drawn["regionId"]
        assert drawn["regionType"] == "USER_DRAWING" and drawn["sourceCoordinateSystem"] == "GCJ02"

        draft = _chat(
            client,
            sessionId="drawn_region_keep",
            message="分析这个区域药店覆盖",
            currentRegionId=rid,
            dataMode="MOCK",
        )
        assert draft["regionResolved"]["regionId"] == rid
        assert draft["regionResolved"]["geometry"] == drawn["geometry"]
        assert draft["regionResolved"]["bbox"] == drawn["bbox"]
        assert draft["canConfirm"] is True

        # Redrawing a different rectangle must replace the old draft region, not keep
        # resolving the first region from the previous draft.
        gj2 = [
            [114.080, 35.310],
            [114.085, 35.310],
            [114.085, 35.315],
            [114.080, 35.315],
        ]
        redrawn = client.post(
            "/api/v1/regions/drawing",
            json={"geometry": {"type": "Polygon", "coordinates": [[*gj2, gj2[0]]]}, "coordinateSystem": "GCJ02"},
        ).json()["data"]
        rid2 = redrawn["regionId"]
        assert rid2 != rid
        second_draft = _chat(
            client,
            sessionId="drawn_region_keep",
            message="使用当前选中的区域",
            currentRegionId=rid2,
            dataMode="MOCK",
        )
        assert second_draft["regionResolved"]["regionId"] == rid2, (
            second_draft["regionResolved"].get("regionId"),
            rid2,
            second_draft.get("reply"),
        )
        assert second_draft["regionResolved"]["geometry"] == redrawn["geometry"]
        draft = second_draft
        drawn, rid = redrawn, rid2

        confirmed = _chat(
            client,
            sessionId="drawn_region_keep",
            message="开始分析",
            confirmationToken=draft["confirmationToken"],
            dataMode="MOCK",
        )
        task = confirmed["taskCreated"]
        assert task is not None, confirmed.get("reply")
        final = wait_task(client, task["taskId"], timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        assert final["regionId"] == rid

        result = client.get(f"/api/v1/tasks/{task['taskId']}/result").json()["data"]
        assert result["region"]["regionId"] == rid
        assert result["region"]["geometryType"] == "Polygon"
        assert result["region"]["vertexCount"] == 5
        assert result["region"]["areaSquareMeters"] == pytest.approx(drawn["areaSquareMeters"])
        assert result["region"]["bbox"] == drawn["bbox"]
        assert result["region"]["centroid"] == drawn["centroid"]

        layer_items = client.get(f"/api/v1/tasks/{task['taskId']}/layers").json()["data"]["items"]
        region_meta = next(item for item in layer_items if item["layerId"] == "region")
        region_layer = client.get(region_meta["url"]).json()["data"]
        layer_geometry = region_layer["geojson"]["features"][0]["geometry"]
        assert layer_geometry == drawn["geometry"]
