"""步行点吸附、道路距离矩阵与需求覆盖评价计算。"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from typing import Any

import networkx as nx
import numpy as np
from shapely.geometry import Point
from shapely.strtree import STRtree

from app.spatial.accessibility.walking_evaluation import evaluate_walking_selection
from app.spatial.accessibility.walking_model import DEFAULT_MAX_SNAP_METERS, WALKING_NETWORK_METHOD, WALKING_NETWORK_VERSION, SnapResult, WalkNetwork


def snap_points_to_network(
    network: WalkNetwork,
    points: np.ndarray | list[tuple[float, float]],
    max_snap_meters: float = DEFAULT_MAX_SNAP_METERS,
    *,
    labels: list[str] | None = None,
) -> list[SnapResult]:
    arr = np.asarray(points, dtype=float) if len(points) else np.empty((0, 2), dtype=float)
    if not math.isfinite(float(max_snap_meters)) or float(max_snap_meters) <= 0:
        raise ValueError("max_snap_meters must be a finite positive value in meters")
    if not network.available or len(arr) == 0:
        return [
            SnapResult(valid=False, reason="NO_WALKING_NETWORK" if not network.available else "NO_POINTS", original=(float(p[0]), float(p[1])) if len(p) >= 2 else None)
            for p in arr
        ]
    tree = STRtree(network.edge_lines)
    results: list[SnapResult] = []
    for p in arr:
        point = Point(float(p[0]), float(p[1]))
        try:
            idx = int(tree.nearest(point))
            line = network.edge_lines[idx]
            if idx >= len(network.edge_nodes) or not network.graph.has_edge(*network.edge_nodes[idx]):
                results.append(SnapResult(valid=False, reason="EDGE_NOT_IN_GRAPH", original=(float(p[0]), float(p[1]))))
                continue
            if line.is_empty or line.length <= 0:
                results.append(SnapResult(valid=False, reason="EMPTY_ROAD_EDGE", original=(float(p[0]), float(p[1]))))
                continue
            along = float(line.project(point))
            snap = line.interpolate(along)
            distance = float(point.distance(snap))
            if not math.isfinite(distance) or distance > float(max_snap_meters):
                results.append(
                    SnapResult(
                        valid=False,
                        reason="SNAP_DISTANCE_EXCEEDED",
                        snapDistanceMeters=distance if math.isfinite(distance) else None,
                        original=(float(p[0]), float(p[1])),
                    )
                )
                continue
            results.append(
                SnapResult(
                    valid=True,
                    snapDistanceMeters=distance,
                    edge=network.edge_nodes[idx],
                    alongFromStart=along,
                    lineLength=float(line.length),
                    snapPoint=(float(snap.x), float(snap.y)),
                    original=(float(p[0]), float(p[1])),
                )
            )
        except Exception:  # noqa: BLE001
            results.append(SnapResult(valid=False, reason="SNAP_FAILED", original=(float(p[0]), float(p[1]))))
    return results

def _edge_impedance(network: WalkNetwork, edge: tuple[Any, Any]) -> float | None:
    """返回边的有限非负阻抗；边不可用/阻抗异常时返回 None（绝不当作 0）。"""
    u, v = edge
    if not network.graph.has_edge(u, v):
        return None
    raw_weight = network.graph[u][v].get("weight")
    try:
        weight = float(raw_weight)
    except (TypeError, ValueError):
        return None
    return weight if math.isfinite(weight) and weight >= 0 else None

def _partial_edge_cost(network: WalkNetwork, edge: tuple[Any, Any], along: float, line_length: float) -> float | None:
    """把“沿边几何距离”换算为按阻抗比例计的等效米数（避免把几何位置直接当阻抗用）。"""
    if line_length is None or float(line_length) <= 0:
        return None
    ratio = max(0.0, min(1.0, float(along) / float(line_length)))
    impedance = _edge_impedance(network, edge)
    if impedance is None:
        return None
    return ratio * impedance

def _dijkstra_from_snap(network: WalkNetwork, snap: SnapResult) -> dict[Any, float]:
    if not snap.valid or snap.edge is None or snap.alongFromStart is None or snap.lineLength is None:
        return {}
    graph = network.graph
    u, v = snap.edge
    line_length = float(snap.lineLength)
    initial_u = _partial_edge_cost(network, (u, v), float(snap.alongFromStart), line_length)
    initial_v = _partial_edge_cost(network, (u, v), line_length - float(snap.alongFromStart), line_length)
    if initial_u is None or initial_v is None:
        return {}
    heap: list[tuple[float, Any]] = []
    best: dict[Any, float] = {}
    for node, initial in ((u, initial_u), (v, initial_v)):
        if initial < best.get(node, float("inf")):
            best[node] = initial
            heapq.heappush(heap, (initial, node))
    while heap:
        dist, node = heapq.heappop(heap)
        if dist > best.get(node, float("inf")):
            continue
        for neighbor, data in graph[node].items():
            nd = dist + float(data.get("weight", 0.0))
            if nd < best.get(neighbor, float("inf")):
                best[neighbor] = nd
                heapq.heappush(heap, (nd, neighbor))
    return best

def _distance_between(
    network: WalkNetwork,
    source_snap: SnapResult,
    target_snap: SnapResult,
    dist_from_source: dict[Any, float],
) -> float | None:
    if not source_snap.valid or not target_snap.valid or source_snap.snapDistanceMeters is None or target_snap.snapDistanceMeters is None:
        return None
    if target_snap.edge is None or target_snap.alongFromStart is None or target_snap.lineLength is None:
        return None
    u, v = target_snap.edge
    line_length = float(target_snap.lineLength)
    along = float(target_snap.alongFromStart)
    path_to_u = dist_from_source.get(u)
    path_to_v = dist_from_source.get(v)
    candidates = []
    partial_u = _partial_edge_cost(network, (u, v), along, line_length)
    partial_v = _partial_edge_cost(network, (u, v), line_length - along, line_length)
    if path_to_u is not None and partial_u is not None:
        candidates.append(float(path_to_u) + partial_u)
    if path_to_v is not None and partial_v is not None:
        candidates.append(float(path_to_v) + partial_v)
    if not candidates:
        return None
    return float(source_snap.snapDistanceMeters) + min(candidates) + float(target_snap.snapDistanceMeters)

def _summarize_snaps(snaps: list[SnapResult]) -> dict[str, Any]:
    valid = [s for s in snaps if s.valid]
    distances = [float(s.snapDistanceMeters) for s in valid if s.snapDistanceMeters is not None]
    # 失效点的 snapDistance 可能记录超限距离；单独统计不计入 valid。
    return {
        "count": len(snaps),
        "snappedCount": len(valid),
        "snapRatio": round(len(valid) / len(snaps), 6) if snaps else 0.0,
        "unsnappedCount": len(snaps) - len(valid),
        "unsnappedReasons": dict(Counter(s.reason or "UNKNOWN" for s in snaps if not s.valid)),
        "maxSnapDistanceMeters": round(max(distances), 3) if distances else None,
        "meanSnapDistanceMeters": round(float(np.mean(distances)), 3) if distances else None,
    }

def compute_walking_accessibility(
    network: WalkNetwork,
    *,
    demand_xy: np.ndarray | list[tuple[float, float]],
    demand_weights: np.ndarray | list[float],
    facility_xy: np.ndarray | list[tuple[float, float]],
    candidate_xy: np.ndarray | list[tuple[float, float]],
    threshold_meters: float,
    max_snap_meters: float = DEFAULT_MAX_SNAP_METERS,
    data_mode: str = "REAL",
    selected_indices: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """返回 (可序列化摘要, 求解用完整矩阵)。距离均包含端点吸附连接距离并明确披露。"""
    demand_arr = np.asarray(demand_xy, dtype=float) if len(demand_xy) else np.empty((0, 2), dtype=float)
    weights = np.asarray(demand_weights, dtype=float) if len(demand_weights) else np.empty(0, dtype=float)
    facilities = np.asarray(facility_xy, dtype=float) if len(facility_xy) else np.empty((0, 2), dtype=float)
    candidates = np.asarray(candidate_xy, dtype=float) if len(candidate_xy) else np.empty((0, 2), dtype=float)
    threshold = float(threshold_meters)
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold_meters must be a finite positive value in meters")
    if not math.isfinite(float(max_snap_meters)) or float(max_snap_meters) <= 0:
        raise ValueError("max_snap_meters must be a finite positive value in meters")
    quality = network.quality or {}
    dem_sampled = int(quality.get("demSampledEdgeCount") or 0)
    traffic_modeled = bool(quality.get("realTimeTrafficModeled"))
    traffic_factor_max = float(quality.get("trafficFactorMax") or 1.0)
    if dem_sampled > 0:
        slope_limitation = (
            f"坡度：OSM incline 标签优先，其余 {dem_sampled} 条路段按 DEM 端点高差/边长估算（状态 {quality.get('demStatus')}，"
            f"公共 DEM 非实测；短于 {quality.get('demMinEdgeLengthMeters')} m、超过 35% 噪声阈值或无高程的路段按平地处理）"
        )
    else:
        slope_limitation = "坡度仅按 OSM incline 标签折算（本次未取得 DEM 高程），无标签道路按平地处理"
    if traffic_modeled:
        traffic_limitation = (
            f"实时路况已接入但为高德交通态势机动车口径代理（匹配 {int(quality.get('trafficMatchedEdgeCount') or 0)} 条步行边，"
            f"最大阻抗系数 {traffic_factor_max:.2f}，快照时间 {quality.get('trafficObservedAt')}）；"
            "非实时步行人流/人行道拥堵，未含实时施工封闭"
        )
    else:
        traffic_limitation = f"实时路况未接入（状态 {quality.get('trafficDataStatus')}）；步行时间不含实时拥堵/施工封闭"
    base: dict[str, Any] = {
        "available": False,
        "status": "INSUFFICIENT",
        "method": WALKING_NETWORK_METHOD,
        "version": WALKING_NETWORK_VERSION,
        "analysisMode": "WALKING_NETWORK",
        "thresholdMeters": threshold,
        "maxSnapMeters": float(max_snap_meters),
        "walkSpeedMps": float(network.walk_speed_mps),
        "walkSpeedLabel": "基准步速 1.25 m/s；阻抗含过街等待/台阶/路面/坡度(incline 或 DEM)折算与可选车行路况代理系数（非实时导航）",
        "dataMode": data_mode,
        "distanceBasis": (
            "OSM 可见步行道路图的无向加权最短路（阻抗以等效步行米计，包含点到最近道路边的吸附连接距离）；"
            "边权=几何长度×台阶/路面/坡度(incline 或 DEM)系数 + 过街等待按基准步速折算的等效米数，可按车行路况代理系数放大；"
            "不连通分量按 ≤ 阈值几何间隙虚拟桥接并单独披露（virtualGapBridge）；步行时间=阻抗/基准步速。"
        ),
        "modelLimitations": [
            slope_limitation,
            "过街等待按 OSM highway=crossing 节点类型取保守固定值（信号灯 20s/无控制 6s/斑马线 4s/未知 8s），非实时信号配时",
            traffic_limitation,
            "无障碍：标准模式不排除台阶；轮椅可达模式（WHEELCHAIR_ACCESSIBLE）排除 wheelchair=no 与无坡道台阶",
            "跨分量仅按 ≤ 阈值的最小几何间隙虚拟桥接（virtualGapBridge），不是真实道路；超过阈值保持不可达并标注原因",
        ],
        "demStatus": quality.get("demStatus"),
        "demSampledEdgeCount": dem_sampled,
        "slopeSourceCounts": dict(quality.get("slopeSourceCounts") or {}),
        "realTimeTrafficModeled": traffic_modeled,
        "trafficDataStatus": quality.get("trafficDataStatus"),
        "trafficObservedAt": quality.get("trafficObservedAt"),
        "trafficMatchedEdgeCount": int(quality.get("trafficMatchedEdgeCount") or 0),
        "trafficFactorMax": traffic_factor_max,
        "trafficNote": (
            f"实时路况为高德交通态势车行路况代理（最大系数 {traffic_factor_max:.2f}），非实时步行人流"
            if traffic_modeled
            else "未接入实时路况（步行时间不含实时拥堵/施工封闭）"
        ),
        "dataQuality": network.quality,
        "networkStats": network.stats,
        "warnings": list(network.warnings),
    }
    if not network.available:
        base["status"] = "INSUFFICIENT_NO_WALKING_NETWORK"
        return base, {"available": False, "status": base["status"]}
    d_snaps = snap_points_to_network(network, demand_arr, max_snap_meters)
    f_snaps = snap_points_to_network(network, facilities, max_snap_meters)
    c_snaps = snap_points_to_network(network, candidates, max_snap_meters)
    demand_snap = _summarize_snaps(d_snaps)
    facility_snap = _summarize_snaps(f_snaps)
    candidate_snap = _summarize_snaps(c_snaps)

    # 每个候选/既有设施作为源点的一次 Dijkstra，复用到达所有需求/候选点的距离。
    facility_runs = [_dijkstra_from_snap(network, snap) for snap in f_snaps]
    candidate_runs = [_dijkstra_from_snap(network, snap) for snap in c_snaps]
    baseline_distances: list[float | None] = []
    for dsnap in d_snaps:
        vals = [_distance_between(network, fsnap, dsnap, run) for fsnap, run in zip(f_snaps, facility_runs, strict=False)]
        finite = [v for v in vals if v is not None and math.isfinite(v)]
        baseline_distances.append(min(finite) if finite else None)
    candidate_distances: list[list[float | None]] = []
    for dsnap in d_snaps:
        row: list[float | None] = []
        for csnap, run in zip(c_snaps, candidate_runs, strict=False):
            row.append(_distance_between(network, csnap, dsnap, run))
        candidate_distances.append(row)
    candidate_candidate: list[list[float | None]] = []
    candidate_to_facility: list[float | None] = []
    for csnap, run in zip(c_snaps, candidate_runs, strict=False):
        row = [_distance_between(network, csnap, other, run) for other in c_snaps]
        candidate_candidate.append(row)
        vals = [_distance_between(network, csnap, fsnap, run) for fsnap in f_snaps]
        finite = [v for v in vals if v is not None and math.isfinite(v)]
        candidate_to_facility.append(min(finite) if finite else None)

    node_components: dict[Any, int] | None = None
    facility_components: set[int | None] = set()

    def component_of_node(node: Any) -> int | None:
        nonlocal node_components
        if node_components is None:
            node_components = {}
            for cid, comp in enumerate(nx.connected_components(network.graph)):
                for item in comp:
                    node_components[item] = cid
        return node_components.get(node)

    for fsnap in f_snaps:
        if fsnap.valid and fsnap.edge:
            facility_components.add(component_of_node(fsnap.edge[0]))

    def unreachable_reason(dsnap: SnapResult) -> str:
        """可达性缺失原因：未吸附 / 无吸附到路网的既有设施 / 跨不连通分量 / 其他。"""
        if not dsnap.valid:
            return dsnap.reason or "UNSNAPPED"
        if not any(s.valid for s in f_snaps):
            return "NO_SNAPPED_FACILITY"
        if dsnap.edge is None:
            return "UNSNAPPED_DEMAND"
        if component_of_node(dsnap.edge[0]) not in facility_components:
            return "CROSS_COMPONENT_UNREACHABLE"
        return "NO_REACHABLE_FACILITY_PATH"

    total_weight = float(np.sum(weights)) if len(weights) else 0.0
    baseline_mask = [bool(d is not None and d <= threshold) for d in baseline_distances]
    baseline_weight = float(sum(float(weights[i]) for i, covered in enumerate(baseline_mask) if covered and i < len(weights)))
    baseline_valid_dists = [d for d in baseline_distances if d is not None and math.isfinite(d)]
    positive_weight_total = float(sum(float(weights[i]) for i in range(len(weights)) if float(weights[i]) > 0))
    blind_weight = float(sum(float(weights[i]) for i in range(len(weights)) if float(weights[i]) > 0 and not baseline_mask[i]))
    blind_indices = [i for i in range(len(weights)) if float(weights[i]) > 0 and not baseline_mask[i]]
    unreachable_reasons_counter: Counter[str] = Counter()
    demand_snap_records: list[dict[str, Any]] = []
    for i, dsnap in enumerate(d_snaps):
        distance = baseline_distances[i]
        reason = None
        if not dsnap.valid:
            reason = dsnap.reason or "UNSNAPPED"
        elif distance is None:
            reason = unreachable_reason(dsnap)
        elif distance > threshold:
            reason = "OUTSIDE_WALKING_SERVICE_THRESHOLD"
        elif not baseline_mask[i]:
            reason = "UNCOVERED"
        if distance is None and i < len(weights) and float(weights[i]) > 0:
            unreachable_reasons_counter[reason or "UNKNOWN"] += 1
        record = {
            "demandIndex": i,
            "weight": round(float(weights[i]) if i < len(weights) else 0.0, 6),
            "snapped": dsnap.valid,
            "snapReason": dsnap.reason,
            "unreachableReason": reason if distance is None else None,
            "baselineDistanceMeters": round(distance, 3) if distance is not None else None,
            "baselineCovered": baseline_mask[i],
            "blindSpot": bool(float(weights[i]) > 0 and not baseline_mask[i]) if i < len(weights) else False,
            "reason": reason,
        }
        demand_snap_records.append(record)

    candidate_summaries: list[dict[str, Any]] = []
    covering: list[list[int]] = [[] for _ in range(len(demand_arr))]
    covered_by_candidate: list[list[int]] = [[] for _ in range(len(candidates))]
    for j in range(len(candidates)):
        gain = 0.0
        overlap = 0.0
        gain_count = 0
        for i in range(len(demand_arr)):
            d = candidate_distances[i][j]
            if d is not None and d <= threshold:
                covering[i].append(j)
                covered_by_candidate[j].append(i)
                w = float(weights[i]) if i < len(weights) else 0.0
                if baseline_mask[i]:
                    overlap += w
                else:
                    gain += w
                    gain_count += 1
        candidate_summaries.append(
            {
                "candidateIndex": j,
                "snapped": c_snaps[j].valid,
                "snapDistanceMeters": round(c_snaps[j].snapDistanceMeters, 3) if c_snaps[j].snapDistanceMeters is not None else None,
                "snapReason": c_snaps[j].reason,
                "coverageGainWeight": round(gain, 6),
                "overlapWithBaselineWeight": round(overlap, 6),
                "newlyCoveredDemandCount": gain_count,
                "nearestExistingRoadDistanceMeters": round(candidate_to_facility[j], 2) if candidate_to_facility[j] is not None else None,
            }
        )

    def _stats(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"meanMeters": None, "medianMeters": None, "p90Meters": None, "worstMeters": None, "meanMinutes": None, "worstMinutes": None}
        arr = np.asarray(values, dtype=float)
        return {
            "meanMeters": round(float(np.mean(arr)), 3),
            "medianMeters": round(float(np.median(arr)), 3),
            "p90Meters": round(float(np.percentile(arr, 90)), 3),
            "worstMeters": round(float(np.max(arr)), 3),
            "meanMinutes": round(float(np.mean(arr)) / max(0.1, network.walk_speed_mps) / 60.0, 3),
            "worstMinutes": round(float(np.max(arr)) / max(0.1, network.walk_speed_mps) / 60.0, 3),
        }

    base.update(
        {
            "available": True,
            "status": network.quality.get("status", "DEGRADED"),
            "demandSnap": demand_snap,
            "facilitySnap": facility_snap,
            "candidateSnap": candidate_snap,
            "totalDemandWeight": round(total_weight, 6),
            "positiveWeightTotal": round(positive_weight_total, 6),
            "baselineCoveredWeight": round(baseline_weight, 6),
            "baselineCoveredDemandCount": int(sum(baseline_mask)),
            "baselineUncoveredWeight": round(blind_weight, 6),
            "baselineBlindSpotCount": len(blind_indices),
            "baselineNetworkCoverageRatio": round(baseline_weight / total_weight, 6) if total_weight > 0 else 0.0,
            "baselineWeightedCoverageRatio": round(baseline_weight / positive_weight_total, 6) if positive_weight_total > 0 else 0.0,
            "baselineTravel": _stats(baseline_valid_dists),
            "baselineUnreachableDemandCount": int(sum(1 for i, d in enumerate(baseline_distances) if d is None and (weights[i] if i < len(weights) else 0) > 0)),
            "candidateCount": len(candidates),
            "demandRecords": demand_snap_records,
            "candidateSummaries": candidate_summaries,
            "unreachableDemandByReason": dict(unreachable_reasons_counter),
            "remainingDisconnectedComponents": int(network.quality.get("componentCountAfterGapBridge") or network.stats.get("connectedComponentCount") or 0),
            "gapBridgeCount": int(network.quality.get("gapBridgeCount") or 0),
            "gapBridgeMaxGapMeters": float(network.quality.get("gapBridgeMaxGapMeters") or 0.0),
            "crossingWaitSecondsApplied": float(network.quality.get("crossingWaitSecondsApplied") or 0.0),
            "walkingTimeNote": (
                "步行分钟数为路网阻抗（长度×台阶/路面/坡度(incline 或 DEM)系数 + 过街等待折算，"
                + ("并叠加高德车行路况代理系数" if traffic_modeled else "未含实时路况")
                + "）/基准步速的估算，不是实时导航或真实个人出行时间。"
            ),
            "dataQualityLimitations": list(network.warnings),
        }
    )
    matrix: dict[str, Any] = {
        "available": True,
        "demandCount": len(demand_arr),
        "candidateCount": len(candidates),
        "weights": weights.tolist(),
        "baselineDistancesMeters": baseline_distances,
        "candidateDistancesMeters": candidate_distances,
        "candidateCandidateDistancesMeters": candidate_candidate,
        "candidateToFacilityDistanceMeters": candidate_to_facility,
        "covering": covering,
        "coveredByCandidate": covered_by_candidate,
        "baselineMask": baseline_mask,
        "eligibleCandidates": [bool(snap.valid) for snap in c_snaps],
        "thresholdMeters": threshold,
        "maxSnapMeters": float(max_snap_meters),
        "dSnaps": d_snaps,
        "fSnaps": f_snaps,
        "cSnaps": c_snaps,
        "summary": base,
    }
    if selected_indices:
        base["selectedEvaluation"] = evaluate_walking_selection(matrix, selected_indices)
    if data_mode == "MOCK":
        base["warnings"].append("MOCK 模式：道路为模拟几何，只能演示路网计算流程，不能代表真实步行可达性")
    return base, matrix
