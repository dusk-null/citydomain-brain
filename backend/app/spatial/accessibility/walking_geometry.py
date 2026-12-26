"""步行路网的几何辅助：线/面规范化、桥梁标签与分量连通性。"""

from __future__ import annotations

import math
from typing import Any

import networkx as nx
import numpy as np
from pyproj import Transformer
from scipy.spatial import cKDTree
from shapely.geometry import LineString, shape

from app.spatial.accessibility.walking_impedance import _truthy_tag
from app.spatial.accessibility.walking_model import _MAX_GAP_BRIDGE_COMPONENTS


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
