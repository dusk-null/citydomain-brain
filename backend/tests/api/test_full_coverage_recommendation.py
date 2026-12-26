"""Full coverage must not recommend new facilities only to shave walking travel distance."""

from __future__ import annotations

from tests.agent.test_task_orchestration import _dataset
from tests.api.test_agent_chat import _chat
from tests.conftest import draw_region, make_client, make_settings, wait_task


def test_auto_budget_full_coverage_does_not_select_travel_only_candidate():
    settings = make_settings(
        data_mode="REAL",
        walking_dem_enabled=False,
        walking_realtime_traffic_enabled=False,
        network_diagnostics_enabled=False,
        osm_online_fallback_enabled=False,
    )
    with make_client(settings) as c:
        container = c.app.state.container
        pharmacy = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [113.939, 22.5315]},
            "properties": {"name": "区域内既有药店", "address": "测试地址"},
        }

        def fake_amap_fetch(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            features = [pharmacy] if dataset_type == "PHARMACY_POI" or "药店" in str(keyword) else []
            return _dataset("PHARMACY_POI" if features else dataset_type, "AMAP", features)

        container.map_data.amap.fetch_pois = fake_amap_fetch
        container.map_data.osm.fetch_facilities = lambda bbox, **kwargs: _dataset("PHARMACY_POI", "OSM", [])
        road = {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[113.935, 22.531], [113.943, 22.532]]},
            "properties": {"name": "测试步行路", "highway": "residential"},
        }
        container.map_data.osm.fetch_bundle = lambda bbox: {
            "roads": _dataset("ROAD", "OSM", [road]),
            "waterways": _dataset("WATERWAY", "OSM", []),
            "bridges": _dataset("BRIDGE_TUNNEL", "OSM", []),
        }
        rid = draw_region(
            c,
            geometry={
                "type": "Polygon",
                "coordinates": [
                    [
                        [113.937, 22.5305],
                        [113.941, 22.5305],
                        [113.941, 22.5325],
                        [113.937, 22.5325],
                        [113.937, 22.5305],
                    ]
                ],
            },
        )
        draft = _chat(
            c,
            sessionId="full_coverage_walking_auto",
            message="分析当前区域药店覆盖情况",
            currentRegionId=rid,
            dataMode="REAL",
        )
        assert draft["taskCreated"] is None and draft["canConfirm"] is True
        assert draft["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
        confirmed = _chat(
            c,
            sessionId="full_coverage_walking_auto",
            confirm=True,
            confirmationToken=draft["confirmationToken"],
            dataMode="REAL",
        )
        tid = confirmed["taskCreated"]["taskId"]
        final = wait_task(c, tid, timeout=45)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        assert result["dataMode"]["effectiveDataMode"] == "REAL"
        assert result["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
        assert result["optimization"]["analysisMode"] == "WALKING_NETWORK"
        walking = result["metrics"]["walkingAccessibility"]
        assert walking["available"] is True
        assert walking["baselineNetworkCoverageRatio"] >= 0.999999
        assert result["metrics"]["coverage"]["areaCoverageRatio"] >= 0.999999
        assert result["metrics"]["demandProxy"]["baselineCoverageRatio"] >= 0.999999
        # The previous bug selected a candidate solely for mean/worst travel-distance gain.
        assert result["optimization"]["status"] == "NO_UNMET_DEMAND"
        assert result["selectedCandidateIds"] == []
        assert result["selectedFacilityCount"] == 0
        assert result["suggestedFacilityCount"] == 0
        assert result["suggestedFacilityCountSource"] == "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"
        assert "出行距离" in result["suggestedFacilityCountRationale"]
        assert result["parameters"]["newFacilityCount"]["effectiveValue"] == 1
        assert result["optimization"]["requestedFacilityCount"] == 1
        markdown = c.get(f"/api/v1/tasks/{tid}/export?format=md").text
        assert "业务建议新增数量：0 家" in markdown
        assert "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE" in markdown
        assert "真实步行路网基线覆盖率" in markdown and "100.0%" in markdown
        assert "## 附录：候选点全量清单（WGS84）" in markdown
