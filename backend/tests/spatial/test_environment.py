"""路网连通性诊断与环境摘要（合成图，不依赖真实数据）。"""

from __future__ import annotations

import networkx as nx

from app.domain.dataset import UnifiedDataset
from app.spatial.environment.analyzer import analyze_environment
from app.spatial.network.graph import analyze_network_graph, build_undirected_graph


def _two_banks(bridge: bool):
    nodes = ["w1", "w2", "e1", "e2"]
    edges = [("w1", "w2"), ("e1", "e2")]
    if bridge:
        edges.append(("w2", "e1"))
    return build_undirected_graph(nodes, edges)


def test_without_bridge_two_river_banks_are_disconnected():
    stats = analyze_network_graph(_two_banks(False))
    assert stats["available"] is True
    assert stats["connectedComponentCount"] == 2
    assert stats["largestComponentRatio"] == 0.5
    assert stats["warnings"]
    assert stats["status"] == "DEGRADED"


def test_with_bridge_or_tunnel_edge_graph_is_connected():
    stats = analyze_network_graph(_two_banks(True))
    assert stats["connectedComponentCount"] == 1
    assert stats["largestComponentRatio"] == 1.0
    # 两端各有 1 个度为 1 的节点：w1、e2
    assert stats["deadEndCount"] == 2
    assert stats["status"] in ("GOOD", "DEGRADED")


def test_proximity_alone_does_not_connect_nodes():
    # 几何上很近但不存在边：两个节点仍是两个分量，算法不会依据距离臆造连接
    graph = nx.Graph()
    graph.add_node("bank_a_node", pos=(0, 0))
    graph.add_node("bank_b_node", pos=(0, 0.00001))
    stats = analyze_network_graph(graph)
    assert stats["connectedComponentCount"] == 2
    assert stats["isolatedNodeCount"] == 2


def test_empty_graph_reports_insufficient():
    stats = analyze_network_graph(nx.Graph())
    assert stats["available"] is False
    assert stats["status"] == "INSUFFICIENT"
    assert stats["warnings"]


def test_directed_graph_is_treated_as_undirected_for_connectivity():
    g = nx.DiGraph()
    g.add_edge("a", "b")
    g.add_edge("b", "c")
    stats = analyze_network_graph(g)
    assert stats["connectedComponentCount"] == 1
    assert stats["nodeCount"] == 3


def _ds(dataset_type, features, *, provider="OSM", quality="GOOD", warnings=None, license_metadata=None):
    return UnifiedDataset(
        dataset_id=f"ds_test_{dataset_type.lower()}",
        dataset_type=dataset_type,
        provider=provider,
        feature_count=len(features),
        geojson={"type": "FeatureCollection", "features": features},
        quality_status=quality,
        warnings=warnings or [],
        license_metadata=license_metadata or {},
    )


def _line(coords, props=None):
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords}, "properties": props or {}}


def test_environment_missing_bridge_tags_gives_evidence_warning_not_claim():
    roads = _ds("ROAD", [_line([[113.90, 22.50], [113.92, 22.50]])])
    waterways = _ds("WATERWAY", [], warnings=["empty"])
    bridges = _ds("BRIDGE_TUNNEL", [], quality="DEGRADED", warnings=["no tags"])
    env = analyze_environment(
        region_area_square_meters=2_500_000.0,
        epsg=32649,
        datasets={"roads": roads, "waterways": waterways, "bridges": bridges},
        network_stats=None,
        network_diagnostics_reason="test",
        data_mode="REAL",
    )
    assert env["bridgeCount"] == 0
    assert env["tunnelCount"] == 0
    joined = " ".join(env["warnings"])
    assert "证据不足" in joined
    assert "不能推断现实中没有桥梁" in joined
    assert env["networkCoverageEnabled"] is False
    assert "欧氏" in env["networkCoverageNote"]
    assert env["roadLengthKilometers"] > 0
    assert env["roadDensityKmPerKm2"] > 0


def test_environment_mock_warns_loudly():
    roads = _ds("ROAD", [_line([[113.90, 22.50], [113.92, 22.50]])], provider="MOCK", quality="DEGRADED", warnings=["mock"])
    env = analyze_environment(
        region_area_square_meters=2_500_000.0,
        epsg=32649,
        datasets={"roads": roads, "waterways": None, "bridges": None},
        network_stats=None,
        network_diagnostics_reason="mock",
        data_mode="MOCK",
    )
    assert any("MOCK" in w for w in env["warnings"])
    assert env["roadLengthKilometers"] > 0
