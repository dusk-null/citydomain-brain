"""Zero existing facilities is a valid baseline for site selection, not DATA_INSUFFICIENT."""

from __future__ import annotations

from tests.agent.test_task_orchestration import _dataset
from tests.conftest import create_task, draw_region, make_client, make_settings, task_events, wait_task


def test_zero_pharmacy_real_walking_network_still_recommends_sites():
    settings = make_settings(
        data_mode="REAL",
        walking_dem_enabled=False,
        walking_realtime_traffic_enabled=False,
        network_diagnostics_enabled=False,
        osm_online_fallback_enabled=False,
    )
    with make_client(settings) as c:
        container = c.app.state.container

        def fake_amap_fetch(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            return _dataset(dataset_type, "AMAP", [])

        container.map_data.amap.fetch_pois = fake_amap_fetch
        container.map_data.osm.fetch_facilities = lambda bbox, **kwargs: _dataset("PHARMACY_POI", "OSM", [])
        road = {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[113.925, 22.528], [113.94, 22.532], [113.95, 22.535]]},
            "properties": {"name": "测试步行路", "highway": "residential"},
        }
        container.map_data.osm.fetch_bundle = lambda bbox: {
            "roads": _dataset("ROAD", "OSM", [road]),
            "waterways": _dataset("WATERWAY", "OSM", []),
            "bridges": _dataset("BRIDGE_TUNNEL", "OSM", []),
        }
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="REAL",
            analysis_config={
                "newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"},
                "serviceThresholdMeters": {"value": 800.0, "source": "USER_EXPLICIT"},
            },
        )
        final = wait_task(c, tid, timeout=45)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        assert result["dataMode"]["effectiveDataMode"] == "REAL"
        assert result["metrics"]["coverage"]["facilityCount"] == 0
        assert result["metrics"]["coverage"]["areaCoverageRatio"] == 0.0
        assert result["candidateCount"] > 0
        assert result["selectedFacilityCount"] >= 1
        assert result["optimization"]["hasSolution"] is True
        assert result["optimization"]["analysisMode"] == "WALKING_NETWORK"
        walking = result["metrics"]["walkingAccessibility"]
        assert walking["available"] is True
        assert walking["baselineCoveredDemandCount"] == 0
        assert walking["baselineNetworkCoverageRatio"] == 0.0
        assert result["suggestedFacilityCount"] >= 1
        assert any("0 家现状基线" in item for item in final.get("warnings") or [])
        types = [item["eventType"] for item in task_events(c, tid)]
        assert "task_failed" not in types and "task_completed" in types
