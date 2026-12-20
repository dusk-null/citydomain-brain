"""真实步行路网图、边吸附与道路距离覆盖矩阵。

与旧版 ``network.py`` 的辅助连通性诊断不同，本模块是路网优先选址的数据基础：
- 只保留允许步行的 OSM highway（foot/access 标签过滤高速/受限道路）；
- 图边权重为几何长度（米），另给出按固定步速估算的步行时间；
- 供需点投影到最近道路 *边*，而不是最近顶点；吸附连接距离单独记录并计入总距离；
- 保留 bridge/tunnel 标签；无 bridge/tunnel 标签却穿过水体多边形的边从步行网络排除；
- 不可吸附/不可达点不计算伪步行距离，单独计数并在结果披露。

候选点仅是路网上的“潜在空间候选位置”，不代表可建设用地、产权或规划许可。
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
import numpy as np
from pyproj import Transformer
from shapely.geometry import LineString, Point, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

from app.spatial.network.graph import analyze_network_graph

WALKING_NETWORK_METHOD = "OSM_WALKING_NETWORK_SHORTEST_PATH"
WALKING_NETWORK_VERSION = "2.0.0"
DEFAULT_WALK_SPEED_MPS = 1.25  # 4.5 km/h，仅作位置相对比较的估算，不是实时步行导航
DEFAULT_MAX_SNAP_METERS = 500.0

_NON_WALKABLE_HIGHWAYS = {
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "construction",
    "proposed",
    "raceway",
    "bus_guideway",
}
_SIDEWALK_VALUES = {"both", "left", "right", "yes", "separate"}
_FALSE_VALUES = {"", "no", "false", "0", "none"}
_NEGATIVE_ACCESS = {"no", "private"}
_POSITIVE_FOOT = {"yes", "designated", "permissive"}


@dataclass
class SnapResult:
    valid: bool
    reason: str | None = None
    snapDistanceMeters: float | None = None
    edge: tuple[Any, Any] | None = None
    alongFromStart: float | None = None
    lineLength: float | None = None
    snapPoint: tuple[float, float] | None = None
    original: tuple[float, float] | None = None


@dataclass
class WalkNetwork:
    graph: nx.Graph
    epsg: int
    edge_lines: list[LineString] = field(default_factory=list)
    edge_nodes: list[tuple[Any, Any]] = field(default_factory=list)
    edge_lengths: list[float] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    quality: dict[str, Any] = field(default_factory=dict)
    water_polygon_count: int = 0
    bridge_dataset_available: bool = False
    walk_speed_mps: float = DEFAULT_WALK_SPEED_MPS

    @property
    def available(self) -> bool:
        return bool(self.graph.number_of_edges() > 0 and self.edge_lines)


def _truthy_tag(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in _FALSE_VALUES


def _classify_way(props: dict[str, Any]) -> tuple[bool, str | None]:
    highway = str(props.get("highway") or "").strip().lower()
    if not highway:
        return False, "NO_HIGHWAY"
    foot = str(props.get("foot") or "").strip().lower()
    access = str(props.get("access") or "").strip().lower()
    sidewalk = str(props.get("sidewalk") or "").strip().lower()
    if foot in {"no", "private", "use_sidepath"}:
        return False, "FOOT_RESTRICTED"
    if access in _NEGATIVE_ACCESS and foot not in _POSITIVE_FOOT:
        return False, "ACCESS_RESTRICTED"
    if highway in {"construction", "proposed", "raceway", "bus_guideway"}:
        return False, "HIGHWAY_NOT_IN_SERVICE_OR_NOT_WALKABLE"
    if highway in _NON_WALKABLE_HIGHWAYS:
        if foot in _POSITIVE_FOOT or sidewalk in _SIDEWALK_VALUES:
            return True, None
        return False, "HIGHWAY_MOTORIZED_OR_TRUNK"
    return True, None


def _line_coords(geometry: dict[str, Any] | None) -> list[list[list[float]]]:
    if not isinstance(geometry, dict):
        return []
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "LineString":
        return [coords]
    if gtype == "MultiLineString":
        return list(coords)
    return []


def _polygon_geometries(geojson: dict[str, Any] | None, tr: Transformer) -> list[Any]:
    result: list[Any] = []
    if not isinstance(geojson, dict):
        return result
    for feature in geojson.get("features", []) or []:
        geom = (feature or {}).get("geometry")
        if not isinstance(geom, dict) or geom.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        try:
            g = shape(geom)
            from shapely.ops import transform as shapely_transform

            g = shapely_transform(tr.transform, g)
            if not g.is_empty and g.is_valid:
                result.append(g)
        except Exception:  # noqa: BLE001 - 单条坏几何不阻断整个网络，质量统计会披露
            continue
    return result


def _bridge_lines_metric(geojson: dict[str, Any] | None, tr: Transformer) -> list[LineString]:
    result: list[LineString] = []
    if not isinstance(geojson, dict):
        return result
    for feature in geojson.get("features", []) or []:
        geom = (feature or {}).get("geometry") or {}
        props = (feature or {}).get("properties") or {}
        if props.get("kind") not in (None, "bridge", "tunnel"):
            if not (_truthy_tag(props.get("bridge")) or _truthy_tag(props.get("tunnel"))):
                continue
        for coords in _line_coords(geom):
            try:
                points = [tuple(tr.transform(float(p[0]), float(p[1]))) for p in coords if len(p) >= 2]
                if len(points) >= 2:
                    result.append(LineString(points))
            except Exception:  # noqa: BLE001
                continue
    return result


def build_walking_network(
    roads_geojson: dict[str, Any] | None,
    epsg: int,
    *,
    water_geojson: dict[str, Any] | None = None,
    bridges_geojson: dict[str, Any] | None = None,
    barriers_geojson: dict[str, Any] | None = None,
    walk_speed_mps: float = DEFAULT_WALK_SPEED_MPS,
) -> WalkNetwork:
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    graph = nx.Graph()
    edge_lines: list[LineString] = []
    edge_nodes: list[tuple[Any, Any]] = []
    edge_lengths: list[float] = []
    excluded_features: Counter[str] = Counter()
    excluded_edges: Counter[str] = Counter()
    road_feature_count = 0
    eligible_features = 0
    bridge_edge_count = 0
    tunnel_edge_count = 0
    water_blocked_edges = 0
    barrier_blocked_edges = 0

    water_polys = _polygon_geometries(water_geojson, tr)
    water_union = unary_union(water_polys) if water_polys else None
    bridge_lines = _bridge_lines_metric(bridges_geojson, tr) if bridges_geojson else []
    bridge_tree = STRtree(bridge_lines) if bridge_lines else None
    barrier_lines: list[LineString] = []
    if isinstance(barriers_geojson, dict):
        for feature in barriers_geojson.get("features", []) or []:
            props = (feature or {}).get("properties") or {}
            if _truthy_tag(props.get("bridge")) or _truthy_tag(props.get("tunnel")):
                continue
            for coords in _line_coords((feature or {}).get("geometry") or {}):
                try:
                    pts = [tuple(tr.transform(float(p[0]), float(p[1]))) for p in coords if len(p) >= 2]
                    if len(pts) >= 2:
                        barrier_lines.append(LineString(pts))
                except Exception:  # noqa: BLE001
                    continue
    barrier_union = unary_union(barrier_lines) if barrier_lines else None

    def bridge_or_tunnel(props: dict[str, Any], line: LineString) -> bool:
        if _truthy_tag(props.get("bridge")) or _truthy_tag(props.get("tunnel")):
            return True
        if bridge_tree is None:
            return False
        try:
            idx = int(bridge_tree.nearest(line))
            return line.distance(bridge_lines[idx]) <= max(2.0, line.length * 0.25)
        except Exception:  # noqa: BLE001
            return False

    def crosses_water(line: LineString) -> bool:
        if water_union is None or water_union.is_empty:
            return False
        try:
            if not line.intersects(water_union):
                return False
            if line.within(water_union) or line.crosses(water_union):
                return True
            inter = line.intersection(water_union)
            return (not inter.is_empty) and inter.length > 0.5
        except Exception:  # noqa: BLE001
            return False

    features = roads_geojson.get("features", []) if isinstance(roads_geojson, dict) else []
    for feature in features or []:
        road_feature_count += 1
        props = (feature or {}).get("properties") or {}
        allowed, reason = _classify_way(props)
        if not allowed:
            excluded_features[str(reason or "NOT_WALKABLE")] += 1
            continue
        eligible_features += 1
        geom = (feature or {}).get("geometry") or {}
        for raw_coords in _line_coords(geom):
            project: list[tuple[float, float]] = []
            for pair in raw_coords:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                try:
                    lng, lat = float(pair[0]), float(pair[1])
                    if not (math.isfinite(lng) and math.isfinite(lat)):
                        continue
                    x, y = tr.transform(lng, lat)
                    project.append((round(float(x), 2), round(float(y), 2)))
                except Exception:  # noqa: BLE001
                    continue
            for a, b in zip(project, project[1:], strict=False):
                if a == b:
                    continue
                length = math.hypot(a[0] - b[0], a[1] - b[1])
                if not math.isfinite(length) or length <= 0:
                    continue
                line = LineString([a, b])
                bridge = _truthy_tag(props.get("bridge")) or bridge_or_tunnel(props, line)
                tunnel = _truthy_tag(props.get("tunnel"))
                if crosses_water(line) and not bridge and not tunnel:
                    water_blocked_edges += 1
                    excluded_edges["WATER_CROSSING_WITHOUT_BRIDGE_TAG"] += 1
                    continue
                if barrier_union is not None and not barrier_union.is_empty and not bridge and not tunnel:
                    try:
                        if line.crosses(barrier_union) or line.within(barrier_union):
                            barrier_blocked_edges += 1
                            excluded_edges["RAILWAY_OR_BARRIER_CROSSING"] += 1
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                edge_key = (a, b) if a <= b else (b, a)
                if graph.has_edge(*edge_key):
                    # 保留最短几何边长；不重复统计同一条边。
                    if length < float(graph[edge_key[0]][edge_key[1]].get("weight", length)):
                        graph[edge_key[0]][edge_key[1]]["weight"] = length
                        graph[edge_key[0]][edge_key[1]]["walkTimeMinutes"] = length / max(0.1, float(walk_speed_mps)) / 60.0
                    continue
                graph.add_edge(
                    edge_key[0],
                    edge_key[1],
                    weight=float(length),
                    lengthMeters=float(length),
                    walkTimeMinutes=float(length / max(0.1, float(walk_speed_mps)) / 60.0),
                    highway=str(props.get("highway") or ""),
                    bridge=bool(bridge),
                    tunnel=bool(tunnel),
                )
                edge_lines.append(line)
                edge_nodes.append(edge_key)
                edge_lengths.append(float(length))
                if bridge:
                    bridge_edge_count += 1
                if tunnel:
                    tunnel_edge_count += 1

    stats = analyze_network_graph(graph)
    warnings: list[str] = []
    if eligible_features == 0 or graph.number_of_edges() == 0:
        warnings.append("按步行 highway/foot/access 规则过滤后没有可用道路边，不能声称真实步行可达性")
    if water_blocked_edges:
        warnings.append(
            f"检测到 {water_blocked_edges} 条未标注 bridge/tunnel 的道路边穿越 OSM 水体多边形，已从步行网络排除；"
            "若桥梁标签缺失，网络连通性可能被低估，必须实地核查"
        )
    if not water_polys:
        warnings.append("未获得 OSM 水体多边形（或水系不完整），无法执行无桥穿水排除；河流/铁路等障碍可达性结论可能偏乐观")
    if barrier_blocked_edges:
        warnings.append(
            f"检测到 {barrier_blocked_edges} 条未标注 bridge/tunnel 的道路边与 OSM railway/barrier 线性障碍相交，已从步行网络排除；"
            "门/闸口或立体交叉标签缺失可能低估可达性，须实地核查"
        )
    if not barrier_lines:
        warnings.append("未获取到 railway/barrier 线性障碍数据：无法验证铁路/围栏穿越；已按 highway 等级与 foot/access 标签排除不可步行道路并保留桥隧")
    if graph.number_of_nodes() == 0:
        status = "INSUFFICIENT"
    elif graph.number_of_edges() == 0 or eligible_features == 0:
        status = "INSUFFICIENT"
    elif stats.get("status") == "DEGRADED" or water_blocked_edges > 0 or barrier_blocked_edges > 0 or not water_polys:
        status = "DEGRADED"
    else:
        status = "GOOD"
    quality = {
        "status": status,
        "roadFeatureCount": road_feature_count,
        "eligibleWalkFeatureCount": eligible_features,
        "excludedFeatures": dict(excluded_features),
        "excludedEdges": dict(excluded_edges),
        "bridgeEdgeCount": bridge_edge_count,
        "tunnelEdgeCount": tunnel_edge_count,
        "waterPolygonCount": len(water_polys),
        "waterBlockedEdgeCount": water_blocked_edges,
        "barrierFeatureCount": len(barrier_lines),
        "barrierBlockedEdgeCount": barrier_blocked_edges,
        "wheelchairOrBarrierData": "AVAILABLE" if barrier_lines else "NOT_AVAILABLE",
        "walkSpeedMps": float(walk_speed_mps),
        "warnings": list(warnings),
    }
    return WalkNetwork(
        graph=graph,
        epsg=int(epsg),
        edge_lines=edge_lines,
        edge_nodes=edge_nodes,
        edge_lengths=edge_lengths,
        stats=stats,
        warnings=warnings,
        quality=quality,
        water_polygon_count=len(water_polys),
        bridge_dataset_available=bool(bridges_geojson and (bridges_geojson.get("features") or [])),
        walk_speed_mps=float(walk_speed_mps),
    )


def snap_points_to_network(
    network: WalkNetwork,
    points: np.ndarray | list[tuple[float, float]],
    max_snap_meters: float = DEFAULT_MAX_SNAP_METERS,
    *,
    labels: list[str] | None = None,
) -> list[SnapResult]:
    arr = np.asarray(points, dtype=float) if len(points) else np.empty((0, 2), dtype=float)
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


def _dijkstra_from_snap(network: WalkNetwork, snap: SnapResult) -> dict[Any, float]:
    if not snap.valid or snap.edge is None or snap.alongFromStart is None or snap.lineLength is None:
        return {}
    graph = network.graph
    u, v = snap.edge
    heap: list[tuple[float, Any]] = []
    best: dict[Any, float] = {}
    for node, initial in ((u, float(snap.alongFromStart)), (v, float(snap.lineLength - snap.alongFromStart))):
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
    source_snap: SnapResult,
    target_snap: SnapResult,
    dist_from_source: dict[Any, float],
) -> float | None:
    if not source_snap.valid or not target_snap.valid or source_snap.snapDistanceMeters is None or target_snap.snapDistanceMeters is None:
        return None
    if target_snap.edge is None or target_snap.alongFromStart is None or target_snap.lineLength is None:
        return None
    u, v = target_snap.edge
    path_to_u = dist_from_source.get(u)
    path_to_v = dist_from_source.get(v)
    candidates = []
    if path_to_u is not None:
        candidates.append(float(path_to_u) + float(target_snap.alongFromStart))
    if path_to_v is not None:
        candidates.append(float(path_to_v) + float(target_snap.lineLength - target_snap.alongFromStart))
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
    base: dict[str, Any] = {
        "available": False,
        "status": "INSUFFICIENT",
        "method": WALKING_NETWORK_METHOD,
        "version": WALKING_NETWORK_VERSION,
        "analysisMode": "WALKING_NETWORK",
        "thresholdMeters": threshold,
        "maxSnapMeters": float(max_snap_meters),
        "walkSpeedMps": float(network.walk_speed_mps),
        "walkSpeedLabel": "固定步速估算（非实时导航，不计坡度/拥堵/过街等待/等灯）",
        "dataMode": data_mode,
        "distanceBasis": "OSM 可见步行道路图的无向加权最短路（米），包含点到最近道路边的吸附连接距离；边权为几何长度；步行时间=距离/固定步速估算。",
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
        vals = [_distance_between(fsnap, dsnap, run) for fsnap, run in zip(f_snaps, facility_runs, strict=False)]
        finite = [v for v in vals if v is not None and math.isfinite(v)]
        baseline_distances.append(min(finite) if finite else None)
    candidate_distances: list[list[float | None]] = []
    for dsnap in d_snaps:
        row: list[float | None] = []
        for csnap, run in zip(c_snaps, candidate_runs, strict=False):
            row.append(_distance_between(csnap, dsnap, run))
        candidate_distances.append(row)
    candidate_candidate: list[list[float | None]] = []
    candidate_to_facility: list[float | None] = []
    for csnap, run in zip(c_snaps, candidate_runs, strict=False):
        row = [_distance_between(csnap, other, run) for other in c_snaps]
        candidate_candidate.append(row)
        vals = [_distance_between(csnap, fsnap, run) for fsnap in f_snaps]
        finite = [v for v in vals if v is not None and math.isfinite(v)]
        candidate_to_facility.append(min(finite) if finite else None)

    total_weight = float(np.sum(weights)) if len(weights) else 0.0
    baseline_mask = [bool(d is not None and d <= threshold) for d in baseline_distances]
    baseline_weight = float(sum(float(weights[i]) for i, covered in enumerate(baseline_mask) if covered and i < len(weights)))
    baseline_valid_dists = [d for d in baseline_distances if d is not None and math.isfinite(d)]
    positive_weight_total = float(sum(float(weights[i]) for i in range(len(weights)) if float(weights[i]) > 0))
    blind_weight = float(sum(float(weights[i]) for i in range(len(weights)) if float(weights[i]) > 0 and not baseline_mask[i]))
    blind_indices = [i for i in range(len(weights)) if float(weights[i]) > 0 and not baseline_mask[i]]
    demand_snap_records: list[dict[str, Any]] = []
    for i, dsnap in enumerate(d_snaps):
        distance = baseline_distances[i]
        reason = None
        if not dsnap.valid:
            reason = dsnap.reason or "UNSNAPPED"
        elif distance is None:
            reason = "NO_REACHABLE_FACILITY_PATH"
        elif distance > threshold:
            reason = "OUTSIDE_WALKING_SERVICE_THRESHOLD"
        elif not baseline_mask[i]:
            reason = "UNCOVERED"
        record = {
            "demandIndex": i,
            "weight": round(float(weights[i]) if i < len(weights) else 0.0, 6),
            "snapped": dsnap.valid,
            "snapReason": dsnap.reason,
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
            "walkingTimeNote": "步行分钟数为路网几何距离/固定步速的估算，不是实时导航或真实个人出行时间。",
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


def evaluate_walking_selection(matrix: dict[str, Any], selected_indices: list[int]) -> dict[str, Any]:
    """对给定候选索引，计算路网覆盖/平均距离/最差距离/重叠/分散性指标（确定性的输入—输出）。"""
    weights = np.asarray(matrix.get("weights") or [], dtype=float)
    baseline = matrix.get("baselineDistancesMeters") or []
    cd = matrix.get("candidateDistancesMeters") or []
    cc = matrix.get("candidateCandidateDistancesMeters") or []
    threshold = float(matrix.get("thresholdMeters") or 0.0)
    selected = sorted({int(j) for j in selected_indices if 0 <= int(j) < int(matrix.get("candidateCount") or 0)})
    n = len(weights)
    after: list[float | None] = []
    for i in range(n):
        vals: list[float] = []
        if i < len(baseline) and baseline[i] is not None:
            vals.append(float(baseline[i]))
        for j in selected:
            if i < len(cd) and j < len(cd[i]) and cd[i][j] is not None:
                vals.append(float(cd[i][j]))
        after.append(min(vals) if vals else None)
    baseline_cover = [i for i in range(n) if i < len(baseline) and baseline[i] is not None and float(baseline[i]) <= threshold]
    after_cover = [i for i in range(n) if after[i] is not None and float(after[i]) <= threshold]
    baseline_weight = float(sum(float(weights[i]) for i in baseline_cover if i < len(weights)))
    after_weight = float(sum(float(weights[i]) for i in after_cover if i < len(weights)))
    total = float(sum(weights)) if len(weights) else 0.0
    added_weight = float(sum(float(weights[i]) for i in after_cover if i not in baseline_cover and i < len(weights)))

    def mean_worst(values: list[float | None], only_valid: bool = True) -> tuple[float | None, float | None, float | None]:
        vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
        if not vals:
            return None, None, None
        return float(np.mean(vals)), float(np.max(vals)), float(np.percentile(vals, 90))

    common_indices = [i for i in range(len(weights)) if i < len(baseline) and baseline[i] is not None and after[i] is not None]
    newly_reachable = [i for i in range(len(weights)) if (i >= len(baseline) or baseline[i] is None) and after[i] is not None]
    b_mean, b_worst, b_p90 = mean_worst([baseline[i] if i < len(baseline) else None for i in common_indices])
    a_mean, a_worst, a_p90 = mean_worst([after[i] if i < len(after) else None for i in common_indices])

    # 新旧服务重叠：新增选中候选覆盖的权重中，已被既有设施覆盖的比例。
    new_cover_weight = 0.0
    overlap_weight = 0.0
    for i in range(n):
        if any(i < len(cd) and j < len(cd[i]) and cd[i][j] is not None and float(cd[i][j]) <= threshold for j in selected):
            w = float(weights[i]) if i < len(weights) else 0.0
            new_cover_weight += w
            if i in baseline_cover:
                overlap_weight += w
    overlap_ratio = overlap_weight / new_cover_weight if new_cover_weight > 0 else (0.0 if selected else None)

    # 需求集合 Jaccard 重叠（不是硬距离阈值）与选中候选之间的路网距离。
    pair_overlaps: list[float] = []
    pair_road_distances: list[float] = []
    pair_road_distance_total = 0
    for a_pos in range(len(selected)):
        for b_pos in range(a_pos + 1, len(selected)):
            ja, jb = selected[a_pos], selected[b_pos]
            sa = {i for i in range(n) if i < len(cd) and ja < len(cd[i]) and cd[i][ja] is not None and float(cd[i][ja]) <= threshold}
            sb = {i for i in range(n) if i < len(cd) and jb < len(cd[i]) and cd[i][jb] is not None and float(cd[i][jb]) <= threshold}
            union = sa | sb
            if union:
                pair_overlaps.append(len(sa & sb) / len(union))
            d = cc[ja][jb] if ja < len(cc) and jb < len(cc[ja]) else None
            pair_road_distance_total += 1
            if d is not None:
                pair_road_distances.append(float(d))

    per_candidate: list[dict[str, Any]] = []
    for j in selected:
        covered_j = {
            i for i in range(n)
            if i < len(cd) and j < len(cd[i]) and cd[i][j] is not None and float(cd[i][j]) <= threshold
        }
        covered_others = {
            i for i in range(n)
            if any(other != j and i < len(cd) and other < len(cd[i]) and cd[i][other] is not None and float(cd[i][other]) <= threshold for other in selected)
        }
        marginal_indices = sorted(i for i in covered_j if i not in baseline_cover and i not in covered_others)
        assigned_indices: list[int] = []
        for i in range(n):
            if i not in covered_j:
                continue
            d_j = float(cd[i][j])  # type: ignore[arg-type]
            other_best = [float(baseline[i])] if i < len(baseline) and baseline[i] is not None else []
            for other in selected:
                if other != j and i < len(cd) and other < len(cd[i]) and cd[i][other] is not None:
                    other_best.append(float(cd[i][other]))
            if not other_best or d_j <= min(other_best) + 1e-9:
                assigned_indices.append(i)
        pair_rows: list[dict[str, Any]] = []
        for other in selected:
            if other == j:
                continue
            d_other = cc[j][other] if j < len(cc) and other < len(cc[j]) else None
            covered_other = {
                i for i in range(n)
                if i < len(cd) and other < len(cd[i]) and cd[i][other] is not None and float(cd[i][other]) <= threshold
            }
            union = covered_j | covered_other
            overlap = len(covered_j & covered_other) / len(union) if union else None
            pair_rows.append(
                {
                    "otherCandidateIndex": other,
                    "roadDistanceMeters": round(float(d_other), 3) if d_other is not None else None,
                    "roadDistanceStatus": "AVAILABLE" if d_other is not None else "CROSS_COMPONENT_OR_UNREACHABLE",
                    "demandCoverageJaccard": round(float(overlap), 6) if overlap is not None else None,
                }
            )
        per_candidate.append(
            {
                "candidateIndex": j,
                "standaloneCoverWeight": round(sum(float(weights[i]) for i in covered_j), 6),
                "marginalCoveredWeightGivenOtherSelected": round(sum(float(weights[i]) for i in marginal_indices), 6),
                "marginalNewDemandCountGivenOtherSelected": len(marginal_indices),
                "marginalDemandIndices": marginal_indices,
                "nearestAssignedDemandIndices": assigned_indices,
                "nearestAssignedWeight": round(sum(float(weights[i]) for i in assigned_indices), 6),
                "overlapWithExistingWeight": round(sum(float(weights[i]) for i in covered_j if i in baseline_cover), 6),
                "otherSelected": pair_rows,
            }
        )
    return {
        "selectedIndices": selected,
        "selectedCount": len(selected),
        "baselineCoveredWeight": round(baseline_weight, 6),
        "afterCoveredWeight": round(after_weight, 6),
        "addedCoveredWeight": round(added_weight, 6),
        "baselineCoverageRatio": round(baseline_weight / total, 6) if total > 0 else 0.0,
        "afterCoverageRatio": round(after_weight / total, 6) if total > 0 else 0.0,
        "coverageImprovement": round((after_weight - baseline_weight) / total, 6) if total > 0 else 0.0,
        "baselineMeanTravelMeters": round(b_mean, 3) if b_mean is not None else None,
        "afterMeanTravelMeters": round(a_mean, 3) if a_mean is not None else None,
        "meanTravelImprovementMeters": round(b_mean - a_mean, 3) if b_mean is not None and a_mean is not None else None,
        "baselineWorstTravelMeters": round(b_worst, 3) if b_worst is not None else None,
        "afterWorstTravelMeters": round(a_worst, 3) if a_worst is not None else None,
        "worstTravelImprovementMeters": round(b_worst - a_worst, 3) if b_worst is not None and a_worst is not None else None,
        "baselineP90TravelMeters": round(b_p90, 3) if b_p90 is not None else None,
        "afterP90TravelMeters": round(a_p90, 3) if a_p90 is not None else None,
        "travelComparableDemandCount": len(common_indices),
        "newlyReachableDemandCount": len(newly_reachable),
        "newlyReachableWeight": round(sum(float(weights[i]) for i in newly_reachable), 6),
        "travelComparisonNote": "均值/最差出行距离仅在基线可计算且新增后仍可计算的需求交集上比较；原先不可达、新增后首次可达的需求单独计入 newlyReachable，不混入改善均值。",
        "newServiceWeight": round(new_cover_weight, 6),
        "overlapWithExistingWeight": round(overlap_weight, 6),
        "overlapWithExistingRatio": round(overlap_ratio, 6) if overlap_ratio is not None else None,
        "pairwiseDemandOverlapJaccardMean": round(float(np.mean(pair_overlaps)), 6) if pair_overlaps else None,
        "pairwiseRoadDistanceMetersMean": round(float(np.mean(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistanceMetersMin": round(float(np.min(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistanceMetersMax": round(float(np.max(pair_road_distances)), 3) if pair_road_distances else None,
        "pairwiseRoadDistancePairCount": pair_road_distance_total,
        "pairwiseRoadDistanceAvailableCount": len(pair_road_distances),
        "pairwiseRoadDistanceUnavailablePairCount": pair_road_distance_total - len(pair_road_distances),
        "afterDistancesMeters": [round(v, 3) if v is not None else None for v in after],
        "baselineCoveredMask": [i in baseline_cover for i in range(n)],
        "afterCoveredMask": [i in after_cover for i in range(n)],
        "overlapMetricNote": "新旧服务重叠=选中新增候选覆盖权重中已被既有设施覆盖的权重/选中新增候选覆盖权重；候选间重叠使用需求覆盖集合 Jaccard，不使用任何固定道路距离阈值制造分散效果。",
        "perCandidate": per_candidate,
    }


def generate_walking_candidate_seeds(
    network: WalkNetwork,
    region_metric: Any,
    *,
    grid_spacing_meters: float,
    max_candidates: int,
    demand_xy: np.ndarray | list[tuple[float, float]] | None = None,
    demand_weights: np.ndarray | list[float] | None = None,
    water_metric: Any | None = None,
    existing_xy: np.ndarray | list[tuple[float, float]] | None = None,
    min_distance_to_existing_meters: float = 0.0,
    demand_influence_meters: float = 300.0,
) -> list[tuple[float, float]]:
    """沿真实步行道路边按面积/候选上限确定的间距采样潜在候选点。

    不是测量地块可建设性；仅产生 ``POTENTIAL_SPATIAL_ROAD_LOCATION``。
    """
    if not network.available or max_candidates <= 0:
        return []
    area = float(region_metric.area) if region_metric is not None and not region_metric.is_empty else 0.0
    spacing = max(20.0, min(float(grid_spacing_meters), math.sqrt(area / max(1, int(max_candidates))) * 0.95))
    demand_arr = np.asarray(demand_xy, dtype=float) if demand_xy is not None and len(demand_xy) else np.empty((0, 2), dtype=float)
    weights = np.asarray(demand_weights, dtype=float) if demand_weights is not None and len(demand_weights) else np.ones(len(demand_arr), dtype=float)
    existing = np.asarray(existing_xy, dtype=float) if existing_xy is not None and len(existing_xy) else np.empty((0, 2), dtype=float)
    raw: list[tuple[float, float]] = []
    for line in network.edge_lines:
        # 在每条边内部按 spacing 采样；边太短则用中点，保留真实道路位置。
        intervals = max(1, int(math.ceil(line.length / spacing)))
        for k in range(intervals):
            if intervals == 1:
                p = line.interpolate(0.5, normalized=True)
            else:
                p = line.interpolate((k + 0.5) / intervals, normalized=True)
            if region_metric is not None and not region_metric.is_empty and not region_metric.covers(p):
                continue
            xy = (float(p.x), float(p.y))
            raw.append(xy)
    # 确定性去重：同一米制位置只保留一次。
    dedup: dict[tuple[float, float], tuple[float, float]] = {}
    for x, y in raw:
        key = (round(x, 1), round(y, 1))
        dedup.setdefault(key, (x, y))
    seeds = list(dedup.values())
    if existing.size:
        seeds = [
            (x, y)
            for x, y in seeds
            if float(np.min(np.sqrt(np.sum((existing - np.array([x, y])) ** 2, axis=1)))) >= float(min_distance_to_existing_meters)
        ]
    if water_metric is not None and not water_metric.is_empty:
        seeds = [(x, y) for x, y in seeds if not water_metric.covers(Point(x, y))]
    if demand_arr.size and len(weights):
        # 需求权重高的道路位置优先作为候选，但所有位置仍来自同一真实道路边采样。
        scored: list[tuple[float, float, float]] = []
        for x, y in seeds:
            d = np.sqrt(np.sum((demand_arr - np.array([x, y])) ** 2, axis=1))
            influence = float(np.sum(weights * np.exp(-d / max(20.0, float(demand_influence_meters)))))
            scored.append((influence, x, y))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        ordered = [(x, y) for _, x, y in scored]
    else:
        ordered = sorted(seeds)
    # 候选采样间距来自面积/候选上限/配置（不是优化器里的任意固定分散阈值）；
    # 避免把所有短 OSM 边的中点当作密集候选。
    selected: list[tuple[float, float]] = []
    min_separation = max(20.0, spacing * 0.75)
    for x, y in ordered:
        if all(math.hypot(x - sx, y - sy) >= min_separation for sx, sy in selected):
            selected.append((x, y))
            if len(selected) >= int(max_candidates):
                break
    return selected


__all__ = [
    "DEFAULT_MAX_SNAP_METERS",
    "DEFAULT_WALK_SPEED_MPS",
    "SnapResult",
    "WALKING_NETWORK_METHOD",
    "WALKING_NETWORK_VERSION",
    "WalkNetwork",
    "build_walking_network",
    "compute_walking_accessibility",
    "evaluate_walking_selection",
    "generate_walking_candidate_seeds",
    "snap_points_to_network",
]
