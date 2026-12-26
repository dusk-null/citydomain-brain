"""真实步行路网图、边吸附与道路距离覆盖矩阵。

与旧版 ``network.py`` 的辅助连通性诊断不同，本模块是路网优先选址的数据基础：
- 只保留允许步行的 OSM highway（foot/access 与可选 wheelchair 标签过滤高速/受限道路）；
- 边阻抗（等效步行米）= 几何长度 × 台阶/路面/坡度系数 + 过街等待按基准步速折算的等效米数，
  可按（车行口径）实时路况代理系数放大；
  坡度优先取 OSM incline 标签，无标签路段由可选 DEM 端点高差/边长估算（公共 DEM，非实测；
  短边/超阈值噪声/无 DEM 时按平地）；过街等待来自 OSM highway=crossing 节点（固定保守值，非实时配时）；
  实时路况为可选高德交通态势（机动车拥堵代理，非步行人流），未启用/失败时显式披露；
- 供需点投影到最近道路 *边*，而不是最近顶点；吸附连接距离单独记录并计入总距离；
- 保留 bridge/tunnel 标签；无 bridge/tunnel 标签却穿过水体多边形的边从步行网络排除；
- 不连通分量按 ≤ 阈值（默认 80 m）的最小节点间隙添加虚拟连接（``virtualGapBridge``，几何间隙，非真实道路），
  并披露条数与最大间隙；超过阈值的分量保持不连通，跨分量需求返回 ``CROSS_COMPONENT_UNREACHABLE`` 原因；
- 不可吸附/不可达点不计算伪步行距离，单独计数并在结果披露。

候选点仅是路网上的“潜在空间候选位置”，不代表可建设用地、产权或规划许可。
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
import numpy as np
from pyproj import Transformer
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

from app.spatial.network.graph import analyze_network_graph

WALKING_NETWORK_METHOD = "OSM_WALKING_NETWORK_SHORTEST_PATH"
WALKING_NETWORK_VERSION = "3.1.0"
DEFAULT_WALK_SPEED_MPS = 1.25  # 基准 4.5 km/h，仅作位置相对比较的估算，不是实时步行导航
DEFAULT_MAX_SNAP_METERS = 500.0
DEFAULT_GAP_BRIDGE_MAX_METERS = 80.0
DEFAULT_DEM_MIN_EDGE_LENGTH_METERS = 20.0
DEFAULT_DEM_MAX_SAMPLE_POINTS = 400
_DEM_MAX_ABS_GRADE = 0.35  # DEM 端点高差推算坡度上限：超过视为建筑/树木/桥隧高程噪声，剔除不用
DEFAULT_TRAFFIC_MATCH_BUFFER_METERS = 30.0
_TRAFFIC_MIN_DIRECTION_ALIGNMENT = 0.5  # |cos(夹角)| ≥ 0.5（约 60° 内）才认为路况路段与步行边同向
TRAFFIC_STATUS_FACTORS = {
    "SMOOTH": 1.0,
    "SLOW": 1.15,
    "CONGESTED": 1.35,
    "SEVERE_CONGESTION": 1.6,
    "UNKNOWN": 1.0,
}
CROSSING_SNAP_TOLERANCE_METERS = 5.0
_MAX_GAP_BRIDGE_COMPONENTS = 400
_STEPS_TERRAIN_FACTOR = 2.2
_SURFACE_TERRAIN_FACTORS = {
    "cobblestone": 1.35,
    "sett": 1.2,
    "gravel": 1.25,
    "fine_gravel": 1.15,
    "unpaved": 1.15,
    "dirt": 1.15,
    "ground": 1.15,
    "grass": 1.25,
    "grass_paver": 1.1,
    "sand": 1.6,
    "mud": 1.6,
}
_SLOPE_IMPEDANCE_FACTOR = 4.0  # 阻抗系数 = 1 + 4 × |坡度|；10% 坡度 → 1.40
_CROSSING_WAIT_SECONDS = {
    "signal": 20.0,
    "zebra": 4.0,
    "marked": 5.0,
    "continental": 4.0,
    "uncontrolled": 6.0,
    "unmarked": 6.0,
    "informal": 6.0,
    "island": 4.0,
    "unknown": 8.0,
}
_WHEELCHAIR_BLOCKED = {"no", "private", "impassable"}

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


def _classify_way(props: dict[str, Any], *, wheelchair_accessible: bool = False) -> tuple[bool, str | None]:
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
    if wheelchair_accessible:
        wheelchair = str(props.get("wheelchair") or "").strip().lower()
        if wheelchair in _WHEELCHAIR_BLOCKED:
            return False, "WHEELCHAIR_RESTRICTED"
        if highway == "steps":
            ramp = str(props.get("ramp") or "").strip().lower()
            ramp_wheelchair = str(props.get("ramp:wheelchair") or "").strip().lower()
            if wheelchair != "yes" and ramp not in {"yes", "true", "1"} and ramp_wheelchair not in {"yes", "true", "1"}:
                return False, "STEPS_WITHOUT_WHEELCHAIR_RAMP"
    if highway in _NON_WALKABLE_HIGHWAYS:
        if foot in _POSITIVE_FOOT or sidewalk in _SIDEWALK_VALUES:
            return True, None
        return False, "HIGHWAY_MOTORIZED_OR_TRUNK"
    return True, None


def _incline_grade(raw: Any) -> tuple[float, str | None]:
    """解析 OSM incline 标签：百分比/比例数值按标注处理，up/down/steep 按保守假定处理。"""
    if raw is None:
        return 0.0, None
    text = str(raw).strip().lower()
    if not text or text in {"no", "0", "0%", "flat", "none"}:
        return 0.0, None
    if text in {"up", "down"}:
        return 0.05, "ASSUMED_DEFAULT_5PCT"
    if text == "steep":
        return 0.15, "ASSUMED_STEEP_15PCT"
    try:
        grade = abs(float(text[:-1])) / 100.0 if text.endswith("%") else abs(float(text)) / 100.0
    except ValueError:
        return 0.0, None
    return (grade, "TAGGED") if grade > 0 else (0.0, None)


def _terrain_factor(highway: str, surface: str) -> tuple[float, str | None]:
    """台阶/路面系数：台阶 2.2 倍阻抗，粗糙路面 1.1–1.6 倍；无标签按 1.0。"""
    if highway == "steps":
        return _STEPS_TERRAIN_FACTOR, "steps"
    factor = float(_SURFACE_TERRAIN_FACTORS.get(surface, 1.0))
    return (factor, surface) if factor > 1.0 else (1.0, None)


def _crossing_wait_seconds(props: dict[str, Any]) -> float:
    """过街等待：按 OSM 过街节点类型取保守固定值（信号灯 20s/无控制 6s/斑马线 4s/未知 8s）。"""
    if str(props.get("foot") or "").strip().lower() in {"no", "private"}:
        return 0.0
    crossing = str(props.get("crossing") or "").strip().lower()
    signal_hint = str(props.get("crossing:signal") or props.get("traffic_signals") or "").strip().lower()
    if crossing == "no":
        return 0.0
    if crossing in {"traffic_signals", "signal"} or signal_hint in {"yes", "true", "1"}:
        return float(_CROSSING_WAIT_SECONDS["signal"])
    if crossing in _CROSSING_WAIT_SECONDS:
        return float(_CROSSING_WAIT_SECONDS[crossing])
    return float(_CROSSING_WAIT_SECONDS["unknown"])


def _crossing_points_metric(crossings_geojson: dict[str, Any] | None, tr: Transformer) -> list[tuple[float, float, float, str]]:
    """将 OSM highway=crossing 节点转换为米制坐标与等待秒数。"""
    result: list[tuple[float, float, float, str]] = []
    if not isinstance(crossings_geojson, dict):
        return result
    for feature in crossings_geojson.get("features", []) or []:
        geom = (feature or {}).get("geometry") or {}
        props = (feature or {}).get("properties") or {}
        if geom.get("type") != "Point":
            continue
        coords = geom.get("coordinates") or []
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            continue
        try:
            lng, lat = float(coords[0]), float(coords[1])
            if not (math.isfinite(lng) and math.isfinite(lat)):
                continue
            x, y = tr.transform(lng, lat)
        except Exception:  # noqa: BLE001
            continue
        wait = _crossing_wait_seconds(props)
        crossing_type = str(props.get("crossing") or "").strip().lower() or "unknown"
        result.append((float(x), float(y), float(wait), crossing_type))
    return result


def _apply_crossing_waits(
    graph: nx.Graph,
    edge_lines: list[LineString],
    edge_nodes: list[tuple[Any, Any]],
    crossings: list[tuple[float, float, float, str]],
    walk_speed_mps: float,
) -> dict[str, Any]:
    """把过街节点匹配到最近步行边并把等待时间折算为阻抗（等效米，加在边权上）。"""
    stats: dict[str, Any] = {"total": len(crossings), "matched": 0, "penaltyEdges": 0, "totalWaitSeconds": 0.0}
    if not crossings or not edge_lines:
        return stats
    speed = max(0.1, float(walk_speed_mps))
    tree = STRtree(edge_lines)
    touched: set[int] = set()
    for x, y, wait, _crossing_type in crossings:
        point = Point(x, y)
        try:
            try:
                candidates = [int(i) for i in np.atleast_1d(tree.query(point, predicate="dwithin", distance=CROSSING_SNAP_TOLERANCE_METERS))]
            except Exception:  # noqa: BLE001
                candidates = []
            if not candidates:
                nearest = int(tree.nearest(point))
                if edge_lines[nearest].distance(point) > CROSSING_SNAP_TOLERANCE_METERS:
                    continue
                candidates = [nearest]
            chosen: int | None = None
            for idx in sorted(candidates):
                seg = edge_lines[idx]
                if seg.length <= 0:
                    continue
                along = float(seg.project(point))
                if 0.0 < along < float(seg.length):
                    chosen = idx
                    break
            if chosen is None:
                chosen = min(candidates, key=lambda i: (float(edge_lines[i].distance(point)), i))
            u, v = edge_nodes[chosen]
            if not graph.has_edge(u, v):
                continue
            data = graph[u][v]
            cost = float(wait) * speed
            data["weight"] = float(data.get("weight", 0.0)) + cost
            data["walkTimeMinutes"] = float(data["weight"]) / speed / 60.0
            data["crossingWaitSeconds"] = float(data.get("crossingWaitSeconds", 0.0)) + float(wait)
            data["crossingCount"] = int(data.get("crossingCount", 0)) + 1
            stats["matched"] += 1
            stats["totalWaitSeconds"] += float(wait)
            touched.add(chosen)
        except Exception:  # noqa: BLE001 - 单个过街节点异常不阻断整网
            continue
    stats["penaltyEdges"] = len(touched)
    stats["totalWaitSeconds"] = round(float(stats["totalWaitSeconds"]), 3)
    return stats


def _apply_dem_slopes(
    graph: nx.Graph,
    candidates: list[dict[str, Any]],
    sampler: Callable[[list[tuple[float, float]]], list[float | None]],
    *,
    walk_speed_mps: float,
    max_sample_points: int,
    min_edge_length_meters: float,
) -> dict[str, Any]:
    """对无 incline 标签、长度达标的路段按 DEM 端点高差/边长推算坡度并更新边阻抗。

    - 端点坐标按 5 位小数去重，采样点数不超过 max_sample_points（超出后其余路段保持平地/标签口径）；
    - 任一端无有效高程则跳过；坡度超过 35% 视为建筑/树木/桥隧高程噪声并剔除；
    - 不修改 edge_lines / edge_lengths，仅更新边权与坡度属性，供后续过街等待与路况因子叠加。
    """
    stats: dict[str, Any] = {
        "eligibleEdges": len(candidates),
        "selectedEdges": 0,
        "requestedPoints": 0,
        "returnedPoints": 0,
        "sampledEdges": 0,
        "rejectedEdges": 0,
        "unavailableEdges": 0,
        "maxPercent": 0.0,
        "sampleLimited": False,
        "minEdgeLengthMeters": float(min_edge_length_meters),
        "error": None,
    }
    if not candidates:
        return stats
    limit = max(0, int(max_sample_points))
    point_index: dict[tuple[float, float], int] = {}
    points: list[tuple[float, float]] = []
    selected: list[dict[str, Any]] = []
    for item in candidates:
        coords = (item["a"], item["b"])
        keys = [(round(float(c[0]), 5), round(float(c[1]), 5)) for c in coords]
        new_count = sum(1 for key in keys if key not in point_index)
        if len(points) + new_count > limit:
            stats["sampleLimited"] = True
            continue
        for coord, key in zip(coords, keys, strict=False):
            if key not in point_index:
                point_index[key] = len(points)
                points.append((float(coord[0]), float(coord[1])))
        selected.append({**item, "aIndex": point_index[keys[0]], "bIndex": point_index[keys[1]]})
    stats["selectedEdges"] = len(selected)
    stats["requestedPoints"] = len(points)
    if not selected:
        stats["unavailableEdges"] = stats["eligibleEdges"]
        return stats
    try:
        raw_values = sampler(points)
        if not isinstance(raw_values, (list, tuple)) or len(raw_values) != len(points):
            raise ValueError(f"高程采样返回点数不匹配（期望 {len(points)}）")
    except Exception as exc:  # noqa: BLE001 - 高程为增强项，失败保留标签/平地口径
        stats["error"] = f"{type(exc).__name__}: {exc}"
        stats["unavailableEdges"] = stats["eligibleEdges"]
        return stats
    elevations: list[float | None] = []
    for value in raw_values:
        try:
            elev = float(value)
        except (TypeError, ValueError):
            elevations.append(None)
            continue
        elevations.append(elev if math.isfinite(elev) and -500.0 <= elev <= 9000.0 else None)
    stats["returnedPoints"] = sum(1 for value in elevations if value is not None)
    speed = max(0.1, float(walk_speed_mps))
    sampled = 0
    rejected = 0
    for item in selected:
        ha = elevations[item["aIndex"]]
        hb = elevations[item["bIndex"]]
        if ha is None or hb is None:
            continue
        length = float(item["length"])
        if not math.isfinite(length) or length <= 0:
            continue
        dh = float(hb) - float(ha)
        grade = abs(dh) / length
        if not math.isfinite(grade) or grade > _DEM_MAX_ABS_GRADE:
            rejected += 1
            continue
        u, v = item["key"]
        if not graph.has_edge(u, v):
            continue
        data = graph[u][v]
        slope_factor = 1.0 + _SLOPE_IMPEDANCE_FACTOR * grade
        impedance = length * float(item["terrainFactor"]) * slope_factor
        data.update(
            {
                "weight": impedance,
                "walkTimeMinutes": impedance / speed / 60.0,
                "slopeFactor": float(slope_factor),
                "slopePercent": round(grade * 100.0, 2),
                "slopeSource": "DEM_SAMPLED",
                "slopeDirection": "UP" if dh > 0 else ("DOWN" if dh < 0 else "FLAT"),
                "demElevationDeltaMeters": round(dh, 2),
            }
        )
        sampled += 1
        stats["maxPercent"] = max(float(stats["maxPercent"]), round(grade * 100.0, 2))
    stats["sampledEdges"] = sampled
    stats["rejectedEdges"] = rejected
    stats["unavailableEdges"] = max(0, len(candidates) - sampled - rejected)
    return stats


def _line_direction(line: LineString) -> tuple[float, float]:
    coords = list(line.coords)
    if len(coords) < 2:
        return 0.0, 0.0
    dx = float(coords[-1][0]) - float(coords[0][0])
    dy = float(coords[-1][1]) - float(coords[0][1])
    norm = math.hypot(dx, dy)
    if norm <= 1e-9:
        return 0.0, 0.0
    return dx / norm, dy / norm


def _apply_traffic_factors(
    graph: nx.Graph,
    edge_lines: list[LineString],
    edge_nodes: list[tuple[Any, Any]],
    traffic_snapshot: dict[str, Any] | None,
    tr: Transformer,
    *,
    buffer_meters: float,
    walk_speed_mps: float,
) -> dict[str, Any]:
    """将（车行口径）路况路段按缓冲+方向匹配到步行边并叠加阻抗系数。

    注：路况为机动车拥堵代理，不是步行人流或人行道实测；匹配不到边时不改变任何阻抗。
    """
    stats: dict[str, Any] = {
        "provided": traffic_snapshot is not None,
        "available": False,
        "status": "NOT_PROVIDED",
        "provider": None,
        "method": None,
        "observedAt": None,
        "roadCount": 0,
        "segmentCount": 0,
        "parsedSegments": 0,
        "knownSegments": 0,
        "matchedSegments": 0,
        "matchedEdges": 0,
        "factorAppliedEdges": 0,
        "statusEdgeCounts": {},
        "maxFactor": 1.0,
        "bufferMeters": float(buffer_meters),
        "realTimeTrafficModeled": False,
        "warnings": [],
    }
    if traffic_snapshot is None:
        return stats
    snapshot = traffic_snapshot if isinstance(traffic_snapshot, dict) else {}
    stats["status"] = str(snapshot.get("status") or ("AVAILABLE" if snapshot.get("available") else "UNAVAILABLE"))
    stats["provider"] = snapshot.get("provider")
    stats["method"] = snapshot.get("method")
    stats["observedAt"] = snapshot.get("observedAt")
    stats["roadCount"] = int(snapshot.get("roadCount") or 0)
    stats["segmentCount"] = int(snapshot.get("segmentCount") or 0)
    stats["warnings"] = [str(item) for item in (snapshot.get("warnings") or [])]
    stats["available"] = bool(snapshot.get("available"))
    if not stats["available"] or not edge_lines:
        return stats
    traffic_lines: list[tuple[LineString, str]] = []
    for road in snapshot.get("roads") or []:
        if not isinstance(road, dict):
            continue
        status = str(road.get("status") or "UNKNOWN").upper()
        if status not in TRAFFIC_STATUS_FACTORS:
            status = "UNKNOWN"
        pts: list[tuple[float, float]] = []
        for point in road.get("polyline") or []:
            try:
                lng, lat = float(point[0]), float(point[1])
                x, y = tr.transform(lng, lat)
            except (TypeError, ValueError, IndexError):
                continue
            if math.isfinite(x) and math.isfinite(y):
                pts.append((float(x), float(y)))
        if len(pts) < 2:
            continue
        try:
            line = LineString(pts)
        except Exception:  # noqa: BLE001
            continue
        if line.length > 0:
            traffic_lines.append((line, status))
    stats["parsedSegments"] = len(traffic_lines)
    known_lines = [(line, status) for line, status in traffic_lines if status != "UNKNOWN"]
    stats["knownSegments"] = len(known_lines)
    if not traffic_lines:
        return stats
    if not known_lines:
        return stats
    buffer_limit = max(1.0, float(buffer_meters))
    tree = STRtree(edge_lines)
    best: dict[int, tuple[float, str]] = {}
    for line, status in known_lines:
        try:
            try:
                idxs = [int(i) for i in np.atleast_1d(tree.query(line, predicate="dwithin", distance=buffer_limit))]
            except Exception:  # noqa: BLE001
                idxs = []
            if not idxs:
                nearest = int(tree.nearest(line))
                if edge_lines[nearest].distance(line) <= buffer_limit:
                    idxs = [nearest]
        except Exception:  # noqa: BLE001
            continue
        if not idxs:
            continue
        stats["matchedSegments"] += 1
        t_dir = _line_direction(line)
        factor = float(TRAFFIC_STATUS_FACTORS.get(status, 1.0))
        for idx in idxs:
            if not (0 <= idx < len(edge_lines)):
                continue
            e_dir = _line_direction(edge_lines[idx])
            alignment = abs(t_dir[0] * e_dir[0] + t_dir[1] * e_dir[1])
            if alignment < _TRAFFIC_MIN_DIRECTION_ALIGNMENT:
                continue
            prev = best.get(idx)
            if prev is None or factor > prev[0]:
                best[idx] = (factor, status)
    if not best:
        return stats
    speed = max(0.1, float(walk_speed_mps))
    counts: Counter[str] = Counter()
    for idx, (factor, status) in best.items():
        if not (0 <= idx < len(edge_nodes)):
            continue
        u, v = edge_nodes[idx]
        if not graph.has_edge(u, v):
            continue
        data = graph[u][v]
        data["trafficStatus"] = status
        data["trafficFactor"] = float(factor)
        data["trafficObservedAt"] = stats["observedAt"]
        counts[status] += 1
        stats["maxFactor"] = max(float(stats["maxFactor"]), factor)
        if factor != 1.0:
            new_weight = float(data.get("weight", 0.0)) * factor
            data["weight"] = new_weight
            data["walkTimeMinutes"] = new_weight / speed / 60.0
            stats["factorAppliedEdges"] += 1
    stats["matchedEdges"] = sum(counts.values())
    stats["statusEdgeCounts"] = dict(counts)
    stats["realTimeTrafficModeled"] = stats["matchedEdges"] > 0
    return stats


def _bridge_components(graph: nx.Graph, *, max_gap_meters: float, walk_speed_mps: float) -> list[float]:
    """按最小节点几何间隙给不连通分量加虚拟连接（Kruskal 阈值，仅修补拓扑断裂）。"""
    gaps: list[float] = []
    max_gap = float(max_gap_meters)
    if graph.number_of_nodes() <= 1 or max_gap <= 0:
        return gaps
    components = [list(c) for c in nx.connected_components(graph)]
    if len(components) <= 1 or len(components) > _MAX_GAP_BRIDGE_COMPONENTS:
        return gaps
    coords = [np.asarray([[float(n[0]), float(n[1])] for n in comp], dtype=float) for comp in components]
    trees = [cKDTree(arr) for arr in coords]
    pairs: list[tuple[float, int, int, tuple[float, float], tuple[float, float]]] = []
    for a in range(len(components)):
        for b in range(a + 1, len(components)):
            small, big = (a, b) if len(components[a]) <= len(components[b]) else (b, a)
            try:
                dists, idxs = trees[big].query(coords[small], k=1)
            except Exception:  # noqa: BLE001
                continue
            pos = int(np.argmin(dists))
            gap = float(dists[pos])
            if not math.isfinite(gap) or gap > max_gap:
                continue
            node_small = components[small][pos]
            node_big = components[big][int(idxs[pos])]
            pairs.append((gap, a, b, (float(node_small[0]), float(node_small[1])), (float(node_big[0]), float(node_big[1]))))
    pairs.sort(key=lambda item: (item[0], item[3], item[4]))
    parent = list(range(len(components)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    speed = max(0.1, float(walk_speed_mps))
    for gap, a, b, na, nb in pairs:
        ra, rb = find(a), find(b)
        if ra == rb:
            continue
        parent[rb] = ra
        weight = max(0.01, float(gap))
        graph.add_edge(
            na,
            nb,
            weight=weight,
            lengthMeters=weight,
            walkTimeMinutes=weight / speed / 60.0,
            highway="virtual_gap_bridge",
            bridge=False,
            tunnel=False,
            steps=False,
            virtualGapBridge=True,
            gapMeters=weight,
            terrainFactor=1.0,
            slopeFactor=1.0,
            slopePercent=0.0,
            slopeSource=None,
            surface=None,
            wheelchair=None,
            crossingWaitSeconds=0.0,
            crossingCount=0,
        )
        gaps.append(weight)
    return gaps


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
    crossings_geojson: dict[str, Any] | None = None,
    walk_speed_mps: float = DEFAULT_WALK_SPEED_MPS,
    wheelchair_accessible: bool = False,
    gap_bridge_max_meters: float = DEFAULT_GAP_BRIDGE_MAX_METERS,
    elevation_sampler: Callable[[list[tuple[float, float]]], list[float | None]] | None = None,
    dem_min_edge_length_meters: float = DEFAULT_DEM_MIN_EDGE_LENGTH_METERS,
    dem_max_sample_points: int = DEFAULT_DEM_MAX_SAMPLE_POINTS,
    traffic_snapshot: dict[str, Any] | None = None,
    traffic_match_buffer_meters: float = DEFAULT_TRAFFIC_MATCH_BUFFER_METERS,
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
    steps_edge_count = 0
    incline_edge_count = 0
    surface_penalized_edge_count = 0
    wheelchair_restricted_edge_count = 0
    max_slope_percent = 0.0
    dem_candidates: list[dict[str, Any]] = []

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
        allowed, reason = _classify_way(props, wheelchair_accessible=wheelchair_accessible)
        if not allowed:
            excluded_features[str(reason or "NOT_WALKABLE")] += 1
            continue
        eligible_features += 1
        geom = (feature or {}).get("geometry") or {}
        highway = str(props.get("highway") or "").strip().lower()
        surface = str(props.get("surface") or "").strip().lower()
        grade, slope_source = _incline_grade(props.get("incline"))
        slope_tag_grade = grade
        slope_tag_source = slope_source
        terrain_factor, terrain_kind = _terrain_factor(highway, surface)
        wheelchair_tag = str(props.get("wheelchair") or "").strip().lower()
        is_steps = highway == "steps"
        wc_restricted = is_steps or wheelchair_tag in _WHEELCHAIR_BLOCKED
        for raw_coords in _line_coords(geom):
            project: list[tuple[float, float]] = []
            raw_points: list[tuple[float, float]] = []
            for pair in raw_coords:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                try:
                    lng, lat = float(pair[0]), float(pair[1])
                    if not (math.isfinite(lng) and math.isfinite(lat)):
                        continue
                    x, y = tr.transform(lng, lat)
                    project.append((round(float(x), 2), round(float(y), 2)))
                    raw_points.append((lng, lat))
                except Exception:  # noqa: BLE001
                    continue
            for seg_idx, (a, b) in enumerate(zip(project, project[1:], strict=False)):
                if a == b:
                    continue
                length = math.hypot(a[0] - b[0], a[1] - b[1])
                if not math.isfinite(length) or length <= 0:
                    continue
                grade = float(slope_tag_grade)
                slope_source = slope_tag_source
                slope_factor = 1.0 + _SLOPE_IMPEDANCE_FACTOR * grade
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
                impedance = float(length) * terrain_factor * slope_factor
                attrs = {
                    "weight": impedance,
                    "lengthMeters": float(length),
                    "walkTimeMinutes": impedance / max(0.1, float(walk_speed_mps)) / 60.0,
                    "highway": highway,
                    "bridge": bool(bridge),
                    "tunnel": bool(tunnel),
                    "steps": bool(is_steps),
                    "terrainFactor": float(terrain_factor),
                    "slopeFactor": float(slope_factor),
                    "slopePercent": round(grade * 100.0, 2),
                    "slopeSource": slope_source or "FLAT",
                    "surface": surface or None,
                    "wheelchair": wheelchair_tag or None,
                    "crossingWaitSeconds": 0.0,
                    "crossingCount": 0,
                }
                edge_key = (a, b) if a <= b else (b, a)
                if graph.has_edge(*edge_key):
                    # 保留阻抗更低的同端点边；不重复统计同一条边。
                    if impedance < float(graph[edge_key[0]][edge_key[1]].get("weight", impedance)):
                        graph[edge_key[0]][edge_key[1]].update(attrs)
                    continue
                graph.add_edge(edge_key[0], edge_key[1], **attrs)
                edge_lines.append(line)
                edge_nodes.append(edge_key)
                edge_lengths.append(float(length))
                if (
                    elevation_sampler is not None
                    and not is_steps
                    and slope_tag_grade <= 0
                    and slope_tag_source is None
                    and seg_idx + 1 < len(raw_points)
                    and length >= float(dem_min_edge_length_meters)
                ):
                    dem_candidates.append(
                        {
                            "key": edge_key,
                            "a": raw_points[seg_idx],
                            "b": raw_points[seg_idx + 1],
                            "length": float(length),
                            "terrainFactor": float(terrain_factor),
                        }
                    )
                if bridge:
                    bridge_edge_count += 1
                if tunnel:
                    tunnel_edge_count += 1
                if is_steps:
                    steps_edge_count += 1
                if grade > 0:
                    incline_edge_count += 1
                    max_slope_percent = max(max_slope_percent, round(grade * 100.0, 2))
                if terrain_kind and terrain_kind != "steps":
                    surface_penalized_edge_count += 1
                if wc_restricted:
                    wheelchair_restricted_edge_count += 1

    if elevation_sampler is None:
        dem_stats: dict[str, Any] = {
            "eligibleEdges": len(dem_candidates),
            "selectedEdges": 0,
            "requestedPoints": 0,
            "returnedPoints": 0,
            "sampledEdges": 0,
            "rejectedEdges": 0,
            "unavailableEdges": len(dem_candidates),
            "maxPercent": 0.0,
            "sampleLimited": False,
            "minEdgeLengthMeters": float(dem_min_edge_length_meters),
            "error": None,
            "status": "NOT_ENABLED",
        }
    else:
        dem_stats = _apply_dem_slopes(
            graph,
            dem_candidates,
            elevation_sampler,
            walk_speed_mps=float(walk_speed_mps),
            max_sample_points=int(dem_max_sample_points),
            min_edge_length_meters=float(dem_min_edge_length_meters),
        )
        if int(dem_stats["sampledEdges"]) > 0:
            dem_stats["status"] = "SAMPLED" if (int(dem_stats["rejectedEdges"]) == 0 and int(dem_stats["unavailableEdges"]) == 0) else "PARTIAL"
        elif int(dem_stats["eligibleEdges"]) == 0:
            dem_stats["status"] = "NO_ELIGIBLE_EDGE"
        elif int(dem_stats.get("selectedEdges") or 0) == 0 and dem_stats.get("sampleLimited"):
            dem_stats["status"] = "SAMPLE_LIMITED"
        else:
            dem_stats["status"] = "UNAVAILABLE"
        if int(dem_stats["sampledEdges"]) > 0:
            max_slope_percent = max(float(max_slope_percent), float(dem_stats["maxPercent"]))
    crossings = _crossing_points_metric(crossings_geojson, tr)
    crossing_stats = _apply_crossing_waits(graph, edge_lines, edge_nodes, crossings, float(walk_speed_mps))
    traffic_stats = _apply_traffic_factors(
        graph,
        edge_lines,
        edge_nodes,
        traffic_snapshot,
        tr,
        buffer_meters=float(traffic_match_buffer_meters),
        walk_speed_mps=float(walk_speed_mps),
    )
    component_count_before = int(nx.number_connected_components(graph)) if graph.number_of_nodes() else 0
    bridge_gaps = _bridge_components(graph, max_gap_meters=float(gap_bridge_max_meters), walk_speed_mps=float(walk_speed_mps))
    stats = analyze_network_graph(graph)
    component_count_after = int(stats.get("connectedComponentCount") or 0)
    slope_source_counts: Counter[str] = Counter()
    for _, _, edge_data in graph.edges(data=True):
        if edge_data.get("virtualGapBridge"):
            slope_source_counts["VIRTUAL_GAP_BRIDGE"] += 1
        else:
            slope_source_counts[str(edge_data.get("slopeSource") or "FLAT")] += 1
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
    if bridge_gaps:
        warnings.append(
            f"原路网存在 {component_count_before} 个不连通分量，已按 ≤{float(gap_bridge_max_meters):.0f} m 的几何间隙添加 {len(bridge_gaps)} 条虚拟连接"
            f"（最大间隙 {max(bridge_gaps):.1f} m，标记 virtualGapBridge）；虚拟连接不是真实可步行道路或过街设施，仅修补拓扑断裂，"
            "可能高估可步行性，必须实地核查"
        )
    elif component_count_after > 1:
        warnings.append(
            f"路网仍存在 {component_count_after} 个互不连通的分量（最小几何间隙超过 {float(gap_bridge_max_meters):.0f} m 阈值或分量过多），"
            "未虚拟桥接；跨分量需求的步行距离保留为空并标注 CROSS_COMPONENT_UNREACHABLE，不以直线距离替代"
        )
    if not crossings:
        warnings.append("未取得 OSM 过街节点（highway=crossing）：未计过街信号/斑马线等待，实际过街延误未建模")
    elif crossing_stats["matched"] == 0:
        warnings.append(f"取得 {len(crossings)} 个过街节点但均未匹配到步行边（容差 {CROSSING_SNAP_TOLERANCE_METERS:.0f} m 内），未计过街等待")
    if incline_edge_count == 0 and int(dem_stats["sampledEdges"]) == 0:
        if elevation_sampler is None:
            warnings.append("OSM 道路未返回 incline 标签且未启用 DEM 高程采样：坡度按平地处理（仅台阶/路面系数生效），坡道可达性结论需实地核查")
        elif dem_stats.get("error"):
            warnings.append(f"DEM 高程采样失败（{dem_stats['error']}）：无 incline 标签路段按平地处理，坡道可达性结论需实地核查")
        elif int(dem_stats["eligibleEdges"]) == 0:
            warnings.append("OSM 道路未返回 incline 标签，且无满足长度阈值的可采样路段：坡度按平地处理，坡道可达性结论需实地核查")
        elif int(dem_stats.get("selectedEdges") or 0) == 0 and dem_stats.get("sampleLimited"):
            warnings.append("DEM 采样点数上限过低（少于单条路段两个端点），未执行任何 DEM 采样：坡度按平地处理")
        else:
            warnings.append("DEM 高程采样未返回有效高程：无 incline 标签路段按平地处理，坡道可达性结论需实地核查")
    elif int(dem_stats["eligibleEdges"]) > 0 and int(dem_stats["sampledEdges"]) < int(dem_stats["eligibleEdges"]) and int(dem_stats["rejectedEdges"]) == 0:
        missing = max(0, int(dem_stats["eligibleEdges"]) - int(dem_stats["sampledEdges"]))
        reason = dem_stats.get("error") or ("达到采样点上限" if dem_stats.get("sampleLimited") else "部分端点无有效高程")
        warnings.append(f"DEM 高程部分缺失（{missing} 条无标签路段未取得坡度，原因：{reason}），这些路段按平地处理")
    if int(dem_stats["rejectedEdges"]) > 0:
        warnings.append(
            f"{int(dem_stats['rejectedEdges'])} 条路段的 DEM 推算坡度超过 {_DEM_MAX_ABS_GRADE * 100:.0f}% 阈值"
            "（疑似建筑/树木/桥隧高程噪声），已剔除并回退为平地"
        )
    if traffic_snapshot is None:
        pass
    elif not bool(traffic_stats["available"]):
        detail = "；".join(str(item) for item in traffic_stats.get("warnings") or []) or f"status={traffic_stats.get('status')}"
        warnings.append(f"实时路况未接入（{detail}）：步行时间不含实时拥堵/施工封闭")
    elif int(traffic_stats["matchedEdges"]) == 0:
        if int(traffic_stats.get("knownSegments") or 0) == 0:
            warnings.append(f"取得实时路况道路 {int(traffic_stats['parsedSegments'])} 条，但状态均为未知/无法解析：未应用路况系数")
        else:
            warnings.append(
                f"取得实时路况道路 {int(traffic_stats['parsedSegments'])} 条，但缓冲 {float(traffic_match_buffer_meters):.0f} m 内未匹配到同向步行边：未应用路况系数"
            )
    else:
        warnings.append(
            f"已应用实时路况（高德交通态势，机动车口径代理）：匹配 {int(traffic_stats['matchedSegments'])} 条道路 / "
            f"{int(traffic_stats['matchedEdges'])} 条步行边，最大阻抗系数 {float(traffic_stats['maxFactor']):.2f}；"
            "不代表实时步行人流或人行道拥堵"
        )
    if wheelchair_accessible:
        warnings.append("已启用轮椅可达模式：排除 wheelchair=no/private 道路与无坡道台阶（见 excludedFeatures 计数），结果不代表普通步行")
    elif wheelchair_restricted_edge_count:
        warnings.append(f"网络包含 {wheelchair_restricted_edge_count} 条台阶或标注 wheelchair 不可行的边；标准模式未排除，轮椅通行结果另见 wheelchairAccessible 模式")
    has_tag_slope = incline_edge_count > 0
    has_dem_slope = int(dem_stats["sampledEdges"]) > 0
    if has_tag_slope and has_dem_slope:
        incline_data_status = "OSM_TAG_AND_DEM"
    elif has_tag_slope:
        incline_data_status = "OSM_TAG_ONLY"
    elif has_dem_slope:
        incline_data_status = "DEM_SAMPLED"
    else:
        incline_data_status = "NOT_AVAILABLE"
    if traffic_stats["realTimeTrafficModeled"]:
        traffic_data_status = "AVAILABLE"
    elif traffic_stats["available"]:
        traffic_data_status = "NO_MATCHED_EDGES"
    elif traffic_snapshot is None:
        traffic_data_status = "NOT_ENABLED"
    else:
        traffic_data_status = str(traffic_stats.get("status") or "UNAVAILABLE")
    if graph.number_of_nodes() == 0:
        status = "INSUFFICIENT"
    elif graph.number_of_edges() == 0 or eligible_features == 0:
        status = "INSUFFICIENT"
    elif (
        stats.get("status") == "DEGRADED"
        or water_blocked_edges > 0
        or barrier_blocked_edges > 0
        or not water_polys
        or bridge_gaps
        or dem_stats.get("status") in {"PARTIAL", "UNAVAILABLE", "SAMPLE_LIMITED"}
    ):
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
        "impedanceModel": "GEOMETRY_X_TERRAIN_SLOPE_PLUS_CROSSING_WAIT",
        "accessibilityMode": "WHEELCHAIR_ACCESSIBLE" if wheelchair_accessible else "STANDARD",
        "componentCountBeforeGapBridge": component_count_before,
        "componentCountAfterGapBridge": component_count_after,
        "gapBridgeMaxAllowedMeters": float(gap_bridge_max_meters),
        "gapBridgeCount": len(bridge_gaps),
        "gapBridgeMaxGapMeters": round(max(bridge_gaps), 3) if bridge_gaps else 0.0,
        "gapBridgeTotalMeters": round(float(sum(bridge_gaps)), 3),
        "crossingNodeCount": int(crossing_stats["total"]),
        "crossingMatchedCount": int(crossing_stats["matched"]),
        "crossingPenaltyEdgeCount": int(crossing_stats["penaltyEdges"]),
        "crossingWaitSecondsApplied": float(crossing_stats["totalWaitSeconds"]),
        "crossingDataStatus": "AVAILABLE" if crossings else "NOT_AVAILABLE",
        "stepsEdgeCount": steps_edge_count,
        "inclineTaggedEdgeCount": incline_edge_count,
        "inclineMaxPercent": float(max_slope_percent),
        "inclineDataStatus": incline_data_status,
        "slopeSourceCounts": dict(slope_source_counts),
        "demStatus": dem_stats["status"],
        "demSampledEdgeCount": int(dem_stats["sampledEdges"]),
        "demRejectedEdgeCount": int(dem_stats["rejectedEdges"]),
        "demUnavailableEdgeCount": int(dem_stats["unavailableEdges"]),
        "demEligibleEdgeCount": int(dem_stats["eligibleEdges"]),
        "demRequestedPointCount": int(dem_stats["requestedPoints"]),
        "demReturnedPointCount": int(dem_stats["returnedPoints"]),
        "demSampleLimitReached": bool(dem_stats["sampleLimited"]),
        "demMinEdgeLengthMeters": float(dem_min_edge_length_meters),
        "demMaxSampledPercent": float(dem_stats["maxPercent"]),
        "demError": dem_stats.get("error"),
        "surfacePenalizedEdgeCount": surface_penalized_edge_count,
        "wheelchairRestrictedEdgeCount": wheelchair_restricted_edge_count,
        "realTimeTrafficModeled": bool(traffic_stats["realTimeTrafficModeled"]),
        "trafficDataStatus": traffic_data_status,
        "trafficSource": traffic_stats["provider"],
        "trafficMethod": traffic_stats["method"],
        "trafficObservedAt": traffic_stats["observedAt"],
        "trafficRoadCount": int(traffic_stats["roadCount"]),
        "trafficMatchedSegmentCount": int(traffic_stats["matchedSegments"]),
        "trafficMatchedEdgeCount": int(traffic_stats["matchedEdges"]),
        "trafficFactorAppliedEdgeCount": int(traffic_stats["factorAppliedEdges"]),
        "trafficStatusEdgeCounts": dict(traffic_stats["statusEdgeCounts"]),
        "trafficFactorMax": float(traffic_stats["maxFactor"]),
        "trafficMatchBufferMeters": float(traffic_match_buffer_meters),
        "trafficModel": "VEHICLE_PROXY" if traffic_stats["realTimeTrafficModeled"] else "NONE",
        "trafficWarnings": list(traffic_stats["warnings"]),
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


def _edge_impedance(network: WalkNetwork, edge: tuple[Any, Any]) -> float:
    """返回边的阻抗（等效步行米）；边不存在时退回 0。"""
    u, v = edge
    if network.graph.has_edge(u, v):
        return float(network.graph[u][v].get("weight", 0.0))
    return 0.0


def _partial_edge_cost(network: WalkNetwork, edge: tuple[Any, Any], along: float, line_length: float) -> float:
    """把“沿边几何距离”换算为按阻抗比例计的等效米数（避免把几何位置直接当阻抗用）。"""
    if line_length is None or float(line_length) <= 0:
        return max(0.0, float(along))
    ratio = max(0.0, min(1.0, float(along) / float(line_length)))
    return ratio * _edge_impedance(network, edge)


def _dijkstra_from_snap(network: WalkNetwork, snap: SnapResult) -> dict[Any, float]:
    if not snap.valid or snap.edge is None or snap.alongFromStart is None or snap.lineLength is None:
        return {}
    graph = network.graph
    u, v = snap.edge
    line_length = float(snap.lineLength)
    initial_u = _partial_edge_cost(network, (u, v), float(snap.alongFromStart), line_length)
    initial_v = _partial_edge_cost(network, (u, v), line_length - float(snap.alongFromStart), line_length)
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
    if path_to_u is not None:
        candidates.append(float(path_to_u) + _partial_edge_cost(network, (u, v), along, line_length))
    if path_to_v is not None:
        candidates.append(float(path_to_v) + _partial_edge_cost(network, (u, v), line_length - along, line_length))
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
                    "roadDistanceStatus": "AVAILABLE" if d_other is not None else "UNREACHABLE_AFTER_COMPONENT_BRIDGE",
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
