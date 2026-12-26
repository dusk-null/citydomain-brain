"""由 OSM 道路/水体/桥隧/坡度和交通输入构建步行网络图。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from typing import Any

import networkx as nx
from pyproj import Transformer
from shapely.geometry import LineString
from shapely.ops import unary_union
from shapely.strtree import STRtree

from app.spatial.accessibility.walking_geometry import _bridge_components, _bridge_lines_metric, _line_coords, _polygon_geometries
from app.spatial.accessibility.walking_impedance import (
    _apply_crossing_waits,
    _apply_dem_slopes,
    _apply_traffic_factors,
    _classify_way,
    _crossing_points_metric,
    _incline_grade,
    _terrain_factor,
    _truthy_tag,
)
from app.spatial.accessibility.walking_model import (
    _DEM_MAX_ABS_GRADE,
    _SLOPE_IMPEDANCE_FACTOR,
    _WHEELCHAIR_BLOCKED,
    CROSSING_SNAP_TOLERANCE_METERS,
    DEFAULT_DEM_MAX_SAMPLE_POINTS,
    DEFAULT_DEM_MIN_EDGE_LENGTH_METERS,
    DEFAULT_GAP_BRIDGE_MAX_METERS,
    DEFAULT_TRAFFIC_MATCH_BUFFER_METERS,
    DEFAULT_WALK_SPEED_MPS,
    WalkNetwork,
)
from app.spatial.network.graph import analyze_network_graph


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
    edge_index_by_key: dict[tuple[Any, Any], int] = {}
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
    invalid_coordinate_points = 0
    duplicate_endpoint_edges = 0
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
                    if not (math.isfinite(lng) and math.isfinite(lat)) or not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
                        invalid_coordinate_points += 1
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
                    duplicate_endpoint_edges += 1
                    if impedance < float(graph[edge_key[0]][edge_key[1]].get("weight", impedance)):
                        graph[edge_key[0]][edge_key[1]].update(attrs)
                        old_index = edge_index_by_key.get(edge_key)
                        if old_index is not None:
                            edge_lines[old_index] = line
                            edge_lengths[old_index] = float(length)
                    continue
                graph.add_edge(edge_key[0], edge_key[1], **attrs)
                edge_index_by_key[edge_key] = len(edge_lines)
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
    if invalid_coordinate_points > 0:
        warnings.append(f"路网数据含 {invalid_coordinate_points} 个越界或非有限坐标点，已剔除；可能影响路网完整性")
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
        or invalid_coordinate_points > 0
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
        "invalidCoordinatePointCount": invalid_coordinate_points,
        "duplicateEndpointEdgeCount": duplicate_endpoint_edges,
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
