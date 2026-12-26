"""任务内部 GIS 节点动态编排 + 可行动失败提示测试。"""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.graph.orchestrator import (
    LAYER_ORDER_PREFERENCE,
    arrange_layers,
    build_task_plan,
    next_node_after,
    record_revision,
)
from app.application.actionable_diagnostics import diagnose_missing_facilities
from app.application.map_data_service import MapDataService
from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.domain.enums import DataMode
from tests.conftest import create_task, draw_region, make_client, make_settings, task_events, wait_task

# --------------------------------------------------------------- unit: planner


def _state(k: int, mode: str = "REAL") -> dict:
    return {
        "parameters": {"newFacilityCount": {"effectiveValue": k, "source": "USER_EXPLICIT"}},
        "requested_data_mode": mode,
    }


def test_task_plan_skips_optimization_only_for_coverage_only():
    plan = build_task_plan(_state(0))
    steps = {step["node"]: step for step in plan["steps"]}
    assert plan["coverageOnly"] is True and plan["optimizationMode"] == "SKIP"
    assert steps["run_optimization"]["mode"] == "SKIP" and steps["run_optimization"]["status"] == "SKIPPED"
    assert steps["generate_candidates"]["mode"] == "BASELINE_ONLY"
    assert steps["run_coverage_analysis"]["mode"] == "RUN"
    assert plan["dataSources"]["sourceOrder"] == ["AMAP_POI", "OSM_OVERPASS_PHARMACY"]

    plan2 = build_task_plan(_state(3))
    steps2 = {step["node"]: step for step in plan2["steps"]}
    assert plan2["coverageOnly"] is False and plan2["optimizationMode"] == "RUN"
    assert steps2["generate_candidates"]["mode"] == "RUN" and steps2["run_optimization"]["mode"] == "RUN"

    mock_plan = build_task_plan(_state(2, "MOCK"))
    assert mock_plan["dataSources"]["sourceOrder"] == ["MOCK_GENERATOR"]


def test_dynamic_routing_skips_optimization_for_coverage_only_and_resumes_like_graph():
    assert next_node_after("generate_candidates", {"task_plan": build_task_plan(_state(0))}) == "build_evidence"
    assert next_node_after("generate_candidates", {"task_plan": build_task_plan(_state(2))}) == "run_optimization"
    assert next_node_after("run_optimization", {"task_plan": build_task_plan(_state(2))}) == "build_evidence"
    assert next_node_after("persist_result", {"task_plan": build_task_plan(_state(2))}) is None
    assert next_node_after("orchestrate_plan", {}) == "acquire_region_data"
    # 缺少计划（旧 checkpoint/单测）退化为固定顺序
    assert next_node_after("generate_candidates", {}) == "run_optimization"


def test_record_revision_and_layer_ordering_are_recorded():
    plan = build_task_plan(_state(0))
    entry = record_revision(plan, node="normalize_spatial_data", kind="DATA_SOURCE_SWITCH", reason="amap empty", fromSource="AMAP_POI", toSource="OSM_OVERPASS_PHARMACY")
    assert entry["revision"] == 1 and plan["revision"] == 1 and plan["revisions"][0]["kind"] == "DATA_SOURCE_SWITCH"
    layers = [
        {"layerId": "candidates"},
        {"layerId": "region"},
        {"layerId": "unknown_layer"},
        {"layerId": "facilities"},
    ]
    ordered = arrange_layers(plan, layers)
    assert [item["layerId"] for item in ordered] == ["region", "facilities", "candidates", "unknown_layer"]
    assert plan["layerPlan"]["layerOrder"] == ["region", "facilities", "candidates", "unknown_layer"]
    assert "run_optimization" not in plan["layerPlan"]["layerOrder"]
    assert set(plan["layerPlan"]["omitted"]) == set(LAYER_ORDER_PREFERENCE) - {"region", "facilities", "candidates"}


# ------------------------------------------------------- unit: actionable hints


def _fake_region():
    return SimpleNamespace(regionId="region_x", centroid=[114.06, 35.30], bbox=[114.05, 35.29, 114.07, 35.31])


def test_missing_facility_diagnostic_returns_distance_and_suggested_radius():
    class FakeMapData:
        def diagnose_nearby_pharmacies(self, center, *, search_radius_m=3000.0):
            assert center == (114.06, 35.30) and search_radius_m == 3000.0
            return {
                "available": True,
                "centerWgs84": [114.06, 35.30],
                "searchedRadiusMeters": 3000.0,
                "nearest": {"name": "医心堂大药房", "address": "测试街", "distanceMeters": 624.0},
                "nearestPharmacies": [{"name": "医心堂大药房", "distanceMeters": 624.0}],
                "suggestedRadiusMeters": 800,
                "dataSource": "AMAP_POI_DIAGNOSTIC",
                "distanceType": "STRAIGHT_LINE_APPROXIMATE",
                "warnings": [],
            }

    result = diagnose_missing_facilities(FakeMapData(), _fake_region(), facility_label="药店")
    actionable = result["actionable"]
    assert actionable["kind"] == "EXPAND_ANALYSIS_RADIUS" and actionable["available"] is True
    assert actionable["nearestFacility"]["name"] == "医心堂大药房"
    assert actionable["suggestedAnalysisRadiusMeters"] == 800
    assert actionable["autoRetry"] is False
    suffix = result["messageSuffix"]
    assert "医心堂大药房" in suffix and "624" in suffix and "800" in suffix and "不会自动创建任务" in suffix


def test_missing_facility_diagnostic_never_fabricates_when_unavailable():
    class BrokenMapData:
        def diagnose_nearby_pharmacies(self, center, *, search_radius_m=3000.0):
            raise RuntimeError("amap offline")

    result = diagnose_missing_facilities(BrokenMapData(), _fake_region())
    actionable = result["actionable"]
    assert actionable["available"] is False and actionable["nearestFacility"] is None
    assert actionable["suggestedAnalysisRadiusMeters"] is None
    assert "624" not in result["messageSuffix"] and "暂不可用" in result["messageSuffix"]
    assert any("RuntimeError" in item for item in actionable["warnings"])

    empty = diagnose_missing_facilities(
        SimpleNamespace(
            diagnose_nearby_pharmacies=lambda center, *, search_radius_m=3000.0: {
                "available": True,
                "centerWgs84": [114.06, 35.30],
                "searchedRadiusMeters": 3000.0,
                "nearest": None,
                "nearestPharmacies": [],
                "suggestedRadiusMeters": None,
                "warnings": [],
            }
        ),
        _fake_region(),
    )
    assert "3000 米内也未检索到药店" in empty["messageSuffix"]


# --------------------------------------------------- unit: map data source switch


def _dataset(dataset_type: str, provider: str = "OSM", features: list[dict] | None = None, *, quality: str = "GOOD") -> UnifiedDataset:
    feats = features or []
    return UnifiedDataset(
        dataset_id=make_dataset_id(provider, dataset_type),
        dataset_type=dataset_type,
        provider=provider,
        data_mode="REAL",
        feature_count=len(feats),
        quality_status=quality,
        geojson={"type": "FeatureCollection", "features": feats},
    )


def _strategy():
    return SimpleNamespace(
        applicationType="PHARMACY",
        config={"facilityPoiKeywords": ["药店"]},
        internal={},
        facilityLabel="药店",
        diagnostic_keywords=("药店", "药房"),
        osm_fallback={"key": "amenity", "value": "pharmacy", "datasetType": "PHARMACY_POI"},
    )


def _service(amap, osm):
    return MapDataService(make_settings(data_mode="REAL"), amap, osm, None)


def test_map_data_switches_to_osm_pharmacy_when_amap_has_no_result():
    pharmacy_features = [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [114.0601, 35.3001]}, "properties": {"name": "OSM 药店 A"}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [114.0631, 35.3021]}, "properties": {"name": "OSM 药店 B"}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [114.0661, 35.3041]}, "properties": {"name": "OSM 药店 C"}},
    ]

    class EmptyAmap:
        def fetch_pois(self, keyword, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            return SimpleNamespace(feature_count=0)

    class OsmWithPharmacies:
        def available(self):
            return True

        def fetch_pharmacies(self, bbox):
            return _dataset("PHARMACY_POI", "OSM", pharmacy_features).model_copy(
                update={"meta": {"retrievalMethod": "OSM_OVERPASS_PHARMACY"}}
            )

        def fetch_bundle(self, bbox):
            return {
                "roads": _dataset("ROAD", features=[]),
                "waterways": _dataset("WATERWAY", features=[]),
                "bridges": _dataset("BRIDGE_TUNNEL", features=[], quality="DEGRADED"),
            }

    outcome = _service(EmptyAmap(), OsmWithPharmacies()).acquire(_fake_region(), DataMode.REAL, _strategy())
    assert outcome.effective_mode == DataMode.REAL
    assert outcome.datasets["pharmacies"].feature_count == 3
    switch = outcome.fallback
    assert switch["kind"] == "DATA_SOURCE_SWITCH" and switch["from"] == "AMAP_POI"
    assert switch["to"] == "OSM_OVERPASS_PHARMACY" and switch["featureCount"] == 3
    assert any("动态切换到" in item and "未使用模拟替代" in item for item in outcome.warnings)
    assert "mock" not in switch["semantics"].lower()


def test_map_data_zero_real_pharmacies_returns_valid_empty_baseline_not_failure():
    class EmptyAmap:
        def fetch_pois(self, keyword, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            return _dataset("PHARMACY_POI", "AMAP", [])

    class OsmEmpty:
        def available(self):
            return True

        def fetch_pharmacies(self, bbox):
            return _dataset("PHARMACY_POI", "OSM", [])

        def fetch_bundle(self, bbox):
            return {
                "roads": _dataset("ROAD", "OSM", []),
                "waterways": _dataset("WATERWAY", "OSM", []),
                "bridges": _dataset("BRIDGE_TUNNEL", "OSM", [], quality="DEGRADED"),
            }

    service = _service(EmptyAmap(), OsmEmpty())
    service.diagnose_nearby_pharmacies = lambda center, *, search_radius_m=3000.0: {  # type: ignore[method-assign]
        "available": True,
        "centerWgs84": [114.06, 35.30],
        "searchedRadiusMeters": 3000.0,
        "nearest": {"name": "医心堂大药房", "address": "测试街", "distanceMeters": 624.0},
        "nearestPharmacies": [{"name": "医心堂大药房", "distanceMeters": 624.0}],
        "suggestedRadiusMeters": 800,
        "dataSource": "AMAP_POI_DIAGNOSTIC",
        "distanceType": "STRAIGHT_LINE_APPROXIMATE",
        "warnings": [],
    }
    outcome = service.acquire(_fake_region(), DataMode.REAL, _strategy())
    assert outcome.effective_mode == DataMode.REAL
    assert outcome.datasets["pharmacies"].feature_count == 0
    assert outcome.datasets["pharmacies"].data_mode == "REAL"
    assert outcome.datasets["pharmacies"].provider in ("AMAP", "OSM")
    assert any("0 家现状基线" in item for item in outcome.warnings)
    assert any("未使用模拟数据替代" in item for item in outcome.warnings)
    assert "mock" not in " ".join(outcome.warnings).lower() or "未使用模拟数据替代" in " ".join(outcome.warnings)


# ------------------------------------------------------------- API integration


def test_real_task_switches_source_and_records_orchestration_events():
    settings = make_settings(data_mode="REAL")
    with make_client(settings) as c:
        container = c.app.state.container
        osm_features = [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [113.926 + i * 0.002, 22.526 + i * 0.001]},
                "properties": {"name": f"OSM 药店{i}", "amenity": "pharmacy"},
            }
            for i in range(4)
        ]

        def fake_amap_fetch(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            return _dataset("PHARMACY_POI", "AMAP", [])

        container.amap.fetch_pois = fake_amap_fetch

        def fake_osm_facilities(bbox, **kwargs):
            assert kwargs["osm_key"] == "amenity" and kwargs["osm_value"] == "pharmacy"
            assert kwargs["dataset_type"] == "PHARMACY_POI"
            return _dataset("PHARMACY_POI", "OSM", osm_features).model_copy(
                update={"meta": {"retrievalMethod": "OSM_OVERPASS_PHARMACY"}}
            )

        container.map_data.osm.fetch_facilities = fake_osm_facilities

        def fake_bundle(bbox):
            return {
                "roads": _dataset("ROAD", "OSM", []),
                "waterways": _dataset("WATERWAY", "OSM", []),
                "bridges": _dataset("BRIDGE_TUNNEL", "OSM", [], quality="DEGRADED"),
            }

        container.map_data.osm.fetch_bundle = fake_bundle
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="REAL",
            analysis_config={"newFacilityCount": {"value": 0, "source": "USER_EXPLICIT"}},
        )
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        plan = result["taskPlan"]
        assert plan["version"] == "task_plan_v1.0.0" and plan["coverageOnly"] is True
        steps = {step["node"]: step for step in plan["steps"]}
        assert steps["run_optimization"]["mode"] == "SKIP"
        # 数据源切换修订 + 图层顺序修订都写入计划
        kinds = [item["kind"] for item in plan["revisions"]]
        assert "DATA_SOURCE_SWITCH" in kinds and "LAYER_PLAN" in kinds
        switch = next(item for item in plan["revisions"] if item["kind"] == "DATA_SOURCE_SWITCH")
        assert switch["fromSource"] == "AMAP_POI" and switch["toSource"] == "OSM_OVERPASS_PHARMACY"
        assert plan["layerPlan"]["layerOrder"]
        assert "run_optimization" not in plan["layerPlan"]["layerOrder"]
        event_list = task_events(c, tid)
        types = [item["eventType"] for item in event_list]
        assert "task_plan_created" in types and "task_plan_revised" in types
        revised = [item for item in event_list if item["eventType"] == "task_plan_revised"]
        assert any(item["data"].get("revision", {}).get("kind") == "DATA_SOURCE_SWITCH" for item in revised)
        assert any(item["data"].get("layerPlan") for item in revised)
        assert "optimization_completed" in types
        # 仅现状不执行组合优化：优化摘要为跳过
        assert result["optimization"]["status"] == "SKIPPED_COVERAGE_ONLY"
        assert result["optimization"]["selectionMethod"] == "NONE_COVERAGE_ONLY"


def test_task_with_zero_real_pharmacies_continues_to_site_selection():
    settings = make_settings(data_mode="REAL")
    with make_client(settings) as c:
        container = c.app.state.container

        def fake_amap_fetch(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            return _dataset("PHARMACY_POI", "AMAP", [])

        container.map_data.amap.fetch_pois = fake_amap_fetch
        container.map_data.osm.fetch_facilities = lambda bbox, **kwargs: _dataset("PHARMACY_POI", "OSM", [])
        container.map_data.osm.fetch_bundle = lambda bbox: {
            "roads": _dataset("ROAD", "OSM", []),
            "waterways": _dataset("WATERWAY", "OSM", []),
            "bridges": _dataset("BRIDGE_TUNNEL", "OSM", [], quality="DEGRADED"),
        }
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="REAL",
            analysis_config={
                "newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"},
                "serviceThresholdMeters": {"value": 800, "source": "USER_EXPLICIT"},
            },
        )
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        assert result["dataMode"]["effectiveDataMode"] == "REAL"
        assert result["parameters"]["newFacilityCount"]["effectiveValue"] == 2
        assert result["metrics"]["coverage"]["facilityCount"] == 0
        assert result["metrics"]["coverage"]["coveredAreaSquareMeters"] == 0.0
        assert result["metrics"]["coverage"]["areaCoverageRatio"] == 0.0
        assert result["metrics"]["coverage"]["uncoveredAreaSquareMeters"] > 0
        assert result["candidateCount"] > 0
        assert result["selectedFacilityCount"] >= 1
        assert len(result["selectedCandidateIds"]) == result["selectedFacilityCount"]
        assert result["optimization"]["hasSolution"] is True
        assert result["suggestedFacilityCountSource"] != "MOCK"
        assert any("0 家现状基线" in item for item in result["limitations"] + final.get("warnings", []))
        events = task_events(c, tid)
        types = [item["eventType"] for item in events]
        assert "task_plan_created" in types and "task_failed" not in types
