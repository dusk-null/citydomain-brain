"""History archive API: reopen previous analyses and restore their region geometry."""

from __future__ import annotations

import pytest

from tests.conftest import create_task, draw_region, make_client, make_settings, wait_task


def test_task_history_lists_recent_analyses_and_region_can_be_restored():
    with make_client(make_settings()) as client:
        rid = draw_region(client)
        config = {
            "newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"},
            "serviceThresholdMeters": {"value": 800, "source": "USER_EXPLICIT"},
        }
        first = create_task(client, rid, prompt="第一次历史分析", data_mode="MOCK", analysis_config=config)
        assert wait_task(client, first, timeout=30)["status"] == "COMPLETED"
        second = create_task(client, rid, prompt="第二次历史分析", data_mode="MOCK", analysis_config=config)
        assert wait_task(client, second, timeout=30)["status"] == "COMPLETED"

        listing = client.get("/api/v1/tasks?limit=1&offset=0")
        assert listing.status_code == 200, listing.text
        data = listing.json()["data"]
        assert data["total"] >= 2 and data["limit"] == 1 and data["offset"] == 0
        assert len(data["items"]) == 1
        newest = data["items"][0]
        assert newest["taskId"] == second
        assert newest["status"] == "COMPLETED"
        assert newest["hasResult"] is True
        assert newest["displayPrompt"] == "第二次历史分析"
        assert newest["regionId"] == rid and newest["regionName"]
        assert newest["regionAreaSquareMeters"] == pytest.approx(6_840_000.0, rel=0.03)
        assert newest["requestedNewFacilityCount"] == 2
        assert newest["suggestedFacilityCount"] is not None
        assert newest["candidateCount"] is not None
        assert newest["areaCoverageRatio"] is not None

        older = client.get("/api/v1/tasks?limit=1&offset=1").json()["data"]["items"][0]
        assert older["taskId"] == first and older["displayPrompt"] == "第一次历史分析"
        # History is ephemeral: other browser sessions and analyses from an earlier
        # backend process are not listed (no accumulation across system restarts).
        other_session = client.get("/api/v1/tasks?sessionId=another_browser_session").json()["data"]
        assert other_session["total"] == 0 and other_session["items"] == []
        service = client.app.state.container.task_service
        original_epoch = service._history_epoch  # noqa: SLF001
        try:
            service._history_epoch = "2999-01-01T00:00:00Z"  # noqa: SLF001
            after_restart = client.get("/api/v1/tasks").json()["data"]
            assert after_restart["total"] == 0 and after_restart["items"] == []
        finally:
            service._history_epoch = original_epoch  # noqa: SLF001
        restored = client.get(f"/api/v1/regions/{rid}/detail")
        assert restored.status_code == 200, restored.text
        region = restored.json()["data"]
        assert region["regionId"] == rid
        assert region["geometryType"] == "Polygon"
        assert len(region["geometry"]["coordinates"][0]) == 5
        assert len(region["bbox"]) == 4

        missing = client.get("/api/v1/regions/region_missing_history/detail")
        assert missing.status_code == 404
