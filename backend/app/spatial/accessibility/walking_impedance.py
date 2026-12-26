"""步行边标签/过街/坡度/交通阻抗系数计算（纯计算，不构建路网）。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from typing import Any

import networkx as nx
import numpy as np
from pyproj import Transformer
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

from app.spatial.accessibility.walking_model import (
    _CROSSING_WAIT_SECONDS,
    _DEM_MAX_ABS_GRADE,
    _FALSE_VALUES,
    _NEGATIVE_ACCESS,
    _NON_WALKABLE_HIGHWAYS,
    _POSITIVE_FOOT,
    _SIDEWALK_VALUES,
    _SLOPE_IMPEDANCE_FACTOR,
    _STEPS_TERRAIN_FACTOR,
    _SURFACE_TERRAIN_FACTORS,
    _TRAFFIC_MIN_DIRECTION_ALIGNMENT,
    _WHEELCHAIR_BLOCKED,
    CROSSING_SNAP_TOLERANCE_METERS,
    TRAFFIC_STATUS_FACTORS,
)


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
