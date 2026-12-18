"""阶段 22：OSM 道路网络最短路径可达性 + 网络口径 MCLP 辅助模型。"""

from __future__ import annotations

from pyproj import Transformer

from app.spatial.accessibility.network import analyze_network_accessibility, build_network_covering_matrix, build_road_graph
from tests.conftest import create_task, draw_region, wait_task


def _xy(tr: Transformer, lng: float, lat: float) -> tuple[float, float]:
    x, y = tr.transform(lng, lat)
    return float(x), float(y)


def _roads_geojson() -> dict:
    # 一个十字形真实几何形状的 OSM 风格道路网（WGS84），节点间隔约 100m
    horizontal = [[round(113.90 + i * 0.001, 6), 22.53] for i in range(0, 41)]
    vertical = [[113.92, round(22.51 + i * 0.001, 6)] for i in range(0, 41)]
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"highway": "primary", "name": "东西路"}, "geometry": {"type": "LineString", "coordinates": horizontal}},
            {"type": "Feature", "properties": {"highway": "primary", "name": "南北路"}, "geometry": {"type": "LineString", "coordinates": vertical}},
        ],
    }


def test_build_road_graph_and_network_accessibility_metrics():
    tr = Transformer.from_crs("EPSG:4326", "EPSG:32650", always_xy=True)
    graph, lines = build_road_graph(_roads_geojson(), 32650)
    assert lines == 2 and graph.number_of_nodes() > 50 and graph.number_of_edges() > 50
    demand = [_xy(tr, 113.905 + i * 0.005, 22.53) for i in range(8)]  # 沿东西路，约 102m 间隔
    facility = [_xy(tr, 113.905, 22.53)]
    candidates = [_xy(tr, 113.935, 22.53), _xy(tr, 113.90, 22.56)]  # 第二个点远离道路（不吸附）
    result = analyze_network_accessibility(
        roads_geojson=_roads_geojson(),
        epsg=32650,
        demand_xy=demand,
        demand_weights=[1.0] * len(demand),
        facility_xy=facility,
        candidate_xy=candidates,
        selected_indices=[0],
        threshold_meters=650.0,
        max_snap_meters=400.0,
        data_mode="REAL",
    )
    assert result["available"] is True and result["status"] in ("GOOD", "DEGRADED")
    assert result["method"] == "OSM_ROAD_NETWORK_SHORTEST_PATH"
    assert result["nodeCount"] == graph.number_of_nodes() and result["edgeCount"] == graph.number_of_edges()
    assert 0.0 < result["baselineNetworkCoverageRatio"] < 1.0
    assert result["selectedNetworkCoverageRatio"] > result["baselineNetworkCoverageRatio"]
    assert result["selectedAddedRatio"] > 0
    assert result["candidateSnappedCount"] == 1 and result["candidateCount"] == 2
    assert result["distanceBasis"] and "限速" in result["distanceBasis"]
    assert any("未吸附" in w or "不可达" in w for w in result["warnings"])


def test_network_covering_matrix_for_network_mclp_is_per_demand_and_baseline_aware():
    tr = Transformer.from_crs("EPSG:4326", "EPSG:32650", always_xy=True)
    demand = [_xy(tr, 113.905 + i * 0.005, 22.53) for i in range(8)]
    facility = [_xy(tr, 113.905, 22.53)]
    candidates = [_xy(tr, 113.935, 22.53), _xy(tr, 113.90, 22.56)]
    matrix = build_network_covering_matrix(
        roads_geojson=_roads_geojson(),
        epsg=32650,
        demand_xy=demand,
        facility_xy=facility,
        candidate_xy=candidates,
        candidate_indices=[0, 1],
        threshold_meters=650.0,
        max_snap_meters=400.0,
    )
    assert matrix["available"] is True
    assert matrix["poolIndices"] == [0, 1]
    assert len(matrix["covering"]) == len(demand)
    assert isinstance(matrix["baselineMask"], list) and any(matrix["baselineMask"])
    assert any(matrix["covering"])  # 候选0覆盖了部分需求点
    assert matrix["candidateSnapRatio"] == 0.5


def test_network_accessibility_unavailable_without_roads():
    result = analyze_network_accessibility(
        roads_geojson={"type": "FeatureCollection", "features": []},
        epsg=32650,
        demand_xy=[(0.0, 0.0)],
        demand_weights=[1.0],
        facility_xy=[],
        candidate_xy=[],
        selected_indices=[],
        threshold_meters=800,
    )
    assert result["available"] is False and result["status"] == "NO_ROAD_NETWORK"


def test_task_result_contains_network_accessibility_and_network_mclp_evidence(client):
    region_id = draw_region(client)
    task_id = create_task(client, region_id, data_mode="MOCK", analysis_config={"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}})
    assert wait_task(client, task_id, timeout=45)["status"] == "COMPLETED"
    result = client.get(f"/api/v1/tasks/{task_id}/result").json()["data"]
    network = result["metrics"]["networkAccessibility"]
    assert network["method"] == "OSM_ROAD_NETWORK_SHORTEST_PATH" and network["version"] == "1.0.0"
    assert "thresholdMeters" in network and "distanceBasis" in network
    if network.get("available"):
        opt = network.get("optimization") or {}
        assert opt.get("model") == "NETWORK_INCREMENTAL_MCLP_CP_SAT"
        assert opt.get("candidatePoolLimit") == 40
        assert "selectedCandidateIds" in opt
    assert any("网络可达性" in item for item in result["limitations"])
    audit = client.get(f"/api/v1/tasks/{task_id}/audit").json()["data"]["entries"]
    if network.get("available"):
        assert any(entry.get("kind") == "skill_call" and entry.get("stage") == "run_optimization_network" for entry in audit)
