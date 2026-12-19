"""OSM 道路网络最短路径可达性（阶段 22）。"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

import networkx as nx
import numpy as np
from pyproj import Transformer
from scipy.spatial import cKDTree

from app.spatial.network.graph import analyze_network_graph

NETWORK_ACCESS_VERSION = "1.0.0"
NETWORK_ACCESS_METHOD = "OSM_ROAD_NETWORK_SHORTEST_PATH"


def _line_parts(geojson: dict[str, Any] | None) -> list[list[list[float]]]:
    parts: list[list[list[float]]] = []
    if not isinstance(geojson, dict):
        return parts
    for feature in geojson.get("features", []) or []:
        geom = (feature or {}).get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        if gtype == "LineString":
            parts.append(coords)
        elif gtype == "MultiLineString":
            parts.extend(coords)
    return parts


def build_road_graph(roads_geojson: dict[str, Any] | None, epsg: int) -> tuple[nx.Graph, int]:
    """把 WGS84 道路 LineString/MultiLineString 投影到 epsg 并构造成无向加权图。"""
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    graph = nx.Graph()
    line_count = 0
    for coords in _line_parts(roads_geojson):
        line_count += 1
        nodes: list[tuple[float, float]] = []
        for pair in coords:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            lng, lat = float(pair[0]), float(pair[1])
            if not (math.isfinite(lng) and math.isfinite(lat)):
                continue
            x, y = tr.transform(lng, lat)
            nodes.append((round(float(x), 2), round(float(y), 2)))
        for a, b in zip(nodes, nodes[1:], strict=False):
            if a == b:
                continue
            length = math.hypot(a[0] - b[0], a[1] - b[1])
            if length <= 0:
                continue
            if graph.has_edge(a, b):
                if length < float(graph[a][b].get("weight", length)):
                    graph[a][b]["weight"] = length
            else:
                graph.add_edge(a, b, weight=length)
    return graph, line_count


def _snap(tree: cKDTree | None, nodes_np: np.ndarray, points: np.ndarray, max_snap: float) -> tuple[list[Any], np.ndarray, np.ndarray]:
    if tree is None or len(points) == 0:
        return [None] * len(points), np.zeros(len(points), dtype=float), np.zeros(len(points), dtype=bool)
    dist, idx = tree.query(points, k=1)
    dist = np.asarray(dist, dtype=float)
    idx = np.asarray(idx, dtype=int)
    valid = dist <= max_snap
    snapped: list[Any] = []
    for j in range(len(points)):
        snapped.append(tuple(float(v) for v in nodes_np[int(idx[j])]) if valid[j] else None)
    return snapped, dist, valid


def _covered_nodes(graph: nx.Graph, source_nodes: Iterable[Any], threshold: float, cache: dict[Any, dict[Any, float]]) -> set[Any]:
    covered: set[Any] = set()
    for node in source_nodes:
        if node is None:
            continue
        if node not in cache:
            try:
                cache[node] = nx.single_source_dijkstra_path_length(graph, node, cutoff=threshold, weight="weight")
            except Exception:  # noqa: BLE001 - 图异常按无覆盖处理并披露
                cache[node] = {}
        covered.update(cache[node].keys())
    return covered


def analyze_network_accessibility(
    *,
    roads_geojson: dict[str, Any] | None,
    epsg: int,
    demand_xy: np.ndarray | list[tuple[float, float]],
    demand_weights: np.ndarray | list[float] | None,
    facility_xy: np.ndarray | list[tuple[float, float]],
    candidate_xy: np.ndarray | list[tuple[float, float]] | None = None,
    selected_indices: Iterable[int] | None = None,
    threshold_meters: float,
    max_snap_meters: float = 500.0,
    data_mode: str = "REAL",
) -> dict[str, Any]:
    """计算真实 OSM 路网最短路径口径的现状/选定方案网络覆盖（辅助指标，不替换欧氏 MCLP 主解）。"""
    demand_arr = np.asarray(demand_xy, dtype=float) if len(demand_xy) else np.empty((0, 2), dtype=float)
    graph, line_count = build_road_graph(roads_geojson, epsg)
    warnings: list[str] = []
    base: dict[str, Any] = {
        "available": False,
        "method": NETWORK_ACCESS_METHOD,
        "version": NETWORK_ACCESS_VERSION,
        "thresholdMeters": float(threshold_meters),
        "maxSnapMeters": float(max_snap_meters),
        "dataMode": data_mode,
        "distanceBasis": "OSM 道路几何构网的无向加权最短路径长度（米）；未建模道路等级限速、单行、拥堵或步行时间",
    }
    if graph.number_of_nodes() == 0:
        base.update({"status": "NO_ROAD_NETWORK", "warnings": ["没有可用于构网的道路 LineString 几何，网络可达性不可用"]})
        return base
    nodes_np = np.asarray(list(graph.nodes()), dtype=float)
    tree = cKDTree(nodes_np)
    demand_arr = np.asarray(demand_xy, dtype=float) if len(demand_xy) else np.empty((0, 2), dtype=float)
    weights = np.asarray(demand_weights, dtype=float) if demand_weights is not None and len(demand_weights) else np.ones(len(demand_arr), dtype=float)
    facilities = np.asarray(facility_xy, dtype=float) if len(facility_xy) else np.empty((0, 2), dtype=float)
    candidates = np.asarray(candidate_xy, dtype=float) if candidate_xy is not None and len(candidate_xy) else np.empty((0, 2), dtype=float)

    demand_nodes, demand_snap_dist, demand_valid = _snap(tree, nodes_np, demand_arr, max_snap_meters)
    fac_nodes, fac_snap_dist, fac_valid = _snap(tree, nodes_np, facilities, max_snap_meters)
    cand_nodes, cand_snap_dist, cand_valid = _snap(tree, nodes_np, candidates, max_snap_meters)

    cache: dict[Any, dict[Any, float]] = {}
    baseline_nodes = _covered_nodes(graph, [n for n in fac_nodes if n is not None], float(threshold_meters), cache)
    baseline_mask = np.array([bool(n is not None and n in baseline_nodes) for n in demand_nodes], dtype=bool) if len(demand_arr) else np.zeros(0, dtype=bool)

    selected = sorted({int(i) for i in (selected_indices or []) if 0 <= int(i) < len(candidates)})
    selected_nodes = [cand_nodes[i] for i in selected if cand_nodes[i] is not None]
    selected_graph_covered = _covered_nodes(graph, selected_nodes, float(threshold_meters), cache)
    selected_mask = np.array([bool(n is not None and n in selected_graph_covered) for n in demand_nodes], dtype=bool) if len(demand_arr) else np.zeros(0, dtype=bool)
    after_mask = baseline_mask | selected_mask
    added_mask = selected_mask & ~baseline_mask

    total_weight = float(np.sum(weights)) if len(weights) else 0.0
    baseline_weight = float(np.sum(weights[baseline_mask])) if len(weights) else 0.0
    after_weight = float(np.sum(weights[after_mask])) if len(weights) else 0.0
    added_weight = float(np.sum(weights[added_mask])) if len(weights) else 0.0
    def ratio(value: float) -> float:
        return value / total_weight if total_weight > 0 else 0.0

    if len(demand_arr) and float(demand_valid.mean()) < 0.8:
        warnings.append(f"需求网格点距最近道路节点超过 {max_snap_meters:g} m 的比例较高（未吸附 {int((~demand_valid).sum())}/{len(demand_arr)}），网络覆盖口径可能低估")
    if len(facilities) and float(fac_valid.mean()) < 0.8:
        warnings.append(f"部分现有药店距最近道路节点超过 {max_snap_meters:g} m（未吸附 {int((~fac_valid).sum())}/{len(facilities)}），其网络覆盖未计入")
    if len(candidates) and float(cand_valid.mean()) < 0.8:
        warnings.append(f"部分候选点距最近道路节点超过 {max_snap_meters:g} m，网络口径下不可达")
    if data_mode == "MOCK":
        warnings.append("MOCK 模式：道路为模拟数据，网络可达性仅用于演示流程，不代表真实路网")
    network_metrics = analyze_network_graph(graph)
    for w in network_metrics.get("warnings") or []:
        if w not in warnings:
            warnings.append(str(w))

    base.update({
        "available": True,
        "status": network_metrics.get("status", "AVAILABLE"),
        "roadFeatureCount": int(len(_line_parts(roads_geojson))),
        "roadLineCount": line_count,
        "nodeCount": graph.number_of_nodes(),
        "edgeCount": graph.number_of_edges(),
        "networkMetrics": {k: v for k, v in network_metrics.items() if k != "warnings"},
        "demandPointCount": int(len(demand_arr)),
        "demandSnappedCount": int(demand_valid.sum()),
        "demandSnapRatio": round(float(demand_valid.mean()), 6) if len(demand_arr) else 0.0,
        "facilityCount": int(len(facilities)),
        "facilitySnappedCount": int(fac_valid.sum()),
        "facilitySnapRatio": round(float(fac_valid.mean()), 6) if len(facilities) else 0.0,
        "candidateCount": int(len(candidates)),
        "candidateSnappedCount": int(cand_valid.sum()),
        "totalDemandWeight": round(total_weight, 6),
        "baselineCoveredWeight": round(baseline_weight, 6),
        "baselineNetworkCoverageRatio": round(ratio(baseline_weight), 6),
        "selectedCount": len(selected),
        "selectedCoveredWeight": round(after_weight, 6) if selected else None,
        "selectedNetworkCoverageRatio": round(ratio(after_weight), 6) if selected else None,
        "selectedAddedWeight": round(added_weight, 6) if selected else None,
        "selectedAddedRatio": round(ratio(added_weight), 6) if selected else None,
        "networkImprovement": round(ratio(after_weight) - ratio(baseline_weight), 6) if selected else None,
        "selectedCandidateIndices": selected,
        "warnings": warnings,
        "note": "网络可达性是道路最短路径长度的辅助口径（米），与欧氏覆盖率/MCLP 主解口径不同；不代表驾车/步行时间，也不代表真实人口或消费行为。",
    })
    return base


def build_network_covering_matrix(
    *,
    roads_geojson: dict[str, Any] | None,
    epsg: int,
    demand_xy: np.ndarray | list[tuple[float, float]],
    facility_xy: np.ndarray | list[tuple[float, float]],
    candidate_xy: np.ndarray | list[tuple[float, float]],
    candidate_indices: Iterable[int],
    threshold_meters: float,
    max_snap_meters: float = 500.0,
) -> dict[str, Any]:
    """为道路网络 MCLP 构网络覆盖矩阵（per-demand 候选索引；候选顺序由 poolIndices 指定）。"""
    pool = sorted({int(i) for i in candidate_indices if 0 <= int(i) < len(candidate_xy)})
    graph, _ = build_road_graph(roads_geojson, epsg)
    if graph.number_of_nodes() == 0 or not pool or len(demand_xy) == 0:
        return {
            "available": False,
            "status": "NO_NETWORK_OR_POOL",
            "covering": [[] for _ in demand_xy],
            "baselineMask": [],
            "poolIndices": pool,
            "warnings": ["缺少可构网道路/候选池/需求点，网络 MCLP 跳过"],
        }
    nodes_np = np.asarray(list(graph.nodes()), dtype=float)
    tree = cKDTree(nodes_np)
    demand_arr = np.asarray(demand_xy, dtype=float) if len(demand_xy) else np.empty((0, 2), dtype=float)
    facilities = np.asarray(facility_xy, dtype=float) if len(facility_xy) else np.empty((0, 2), dtype=float)
    candidates = np.asarray(candidate_xy, dtype=float) if len(candidate_xy) else np.empty((0, 2), dtype=float)
    d_nodes, _, d_valid = _snap(tree, nodes_np, demand_arr, max_snap_meters)
    f_nodes, _, f_valid = _snap(tree, nodes_np, facilities, max_snap_meters)
    c_nodes, _, c_valid = _snap(tree, nodes_np, candidates, max_snap_meters)
    cache: dict[Any, dict[Any, float]] = {}
    baseline_nodes = _covered_nodes(graph, [n for n in f_nodes if n is not None], float(threshold_meters), cache)
    baseline_mask = [bool(n is not None and n in baseline_nodes) for n in d_nodes]
    covering: list[list[int]] = [[] for _ in range(len(demand_arr))]
    covered_for_candidate: list[list[int]] = [[] for _ in pool]
    for pos, cand_index in enumerate(pool):
        node = c_nodes[cand_index]
        if node is None:
            continue
        dist = _covered_nodes(graph, [node], float(threshold_meters), cache)
        for demand_index, demand_node in enumerate(d_nodes):
            if demand_node is not None and demand_node in dist:
                covered_for_candidate[pos].append(demand_index)
                covering[demand_index].append(pos)
    warnings: list[str] = []
    if len(demand_arr) and float(d_valid.mean()) < 0.8:
        warnings.append(f"网络 MCLP：需求网格点未吸附到道路节点比例较高（已吸附 {int(d_valid.sum())}/{len(demand_arr)}）")
    if len(pool) and float(c_valid[pool].mean()) < 0.8:
        warnings.append("网络 MCLP：部分候选点无法吸附到道路节点，网络口径下无覆盖")
    snapped_candidates = int(sum(1 for idx in pool if c_valid[idx]))
    link_count = int(sum(len(row) for row in covering))
    available = bool(pool and snapped_candidates > 0 and link_count > 0)
    status = "OK" if available else ("NO_SNAPPED_CANDIDATE" if pool and snapped_candidates == 0 else "NO_COVERAGE_LINK")
    if not available:
        warnings.append(
            "网络 MCLP：候选点无法吸附到道路节点" if snapped_candidates == 0 else "网络 MCLP：在服务阈值内没有候选点可到达的需求节点，网络覆盖增益不可计算"
        )
    return {
        "available": available,
        "status": status if pool else "EMPTY_POOL",
        "covering": covering,
        "coveredByCandidate": covered_for_candidate,
        "baselineMask": baseline_mask,
        "poolIndices": pool,
        "demandSnapRatio": round(float(d_valid.mean()), 6) if len(demand_arr) else 0.0,
        "candidateSnapRatio": round(float(c_valid[pool].mean()), 6) if len(pool) else 0.0,
        "snappedCandidateCount": snapped_candidates,
        "coverLinkCount": link_count,
        "warnings": warnings,
    }


__all__ = [
    "NETWORK_ACCESS_METHOD",
    "NETWORK_ACCESS_VERSION",
    "analyze_network_accessibility",
    "build_road_graph",
    "build_network_covering_matrix",
]
