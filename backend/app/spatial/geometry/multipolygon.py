"""OSM multipolygon relation 水体几何组装（纯函数，无网络/无状态）。

只负责把 relation 的 outer/inner member ways 拼成闭环、识别孔洞并校验；任何缺失/未闭合/
无效/无法归属的 ring 都返回 issue，由 provider 显式标记数据质量下降，而不是静默忽略。
"""

from __future__ import annotations

import math
from typing import Any

from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

Point2D = tuple[float, float]


def _clean_segment(raw: Any) -> list[Point2D]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[Point2D] = []
    for point in raw:
        try:
            if isinstance(point, dict):
                lon, lat = float(point["lon"]), float(point["lat"])
            else:
                lon, lat = float(point[0]), float(point[1])
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(lon) and math.isfinite(lat)):
            continue
        p = (round(lon, 8), round(lat, 8))
        if not out or out[-1] != p:
            out.append(p)
    return out


def _assemble_rings(segments: list[list[Point2D]], label: str) -> tuple[list[list[Point2D]], list[str]]:
    rings: list[list[Point2D]] = []
    issues: list[str] = []
    pending = [list(seg) for seg in segments if len(seg) >= 2]
    while pending:
        ring = pending.pop(0)
        while ring[0] != ring[-1]:
            joined = False
            for index, segment in enumerate(pending):
                if segment[0] == ring[-1]:
                    ring += segment[1:]
                elif segment[-1] == ring[-1]:
                    ring += list(reversed(segment))[1:]
                elif segment[-1] == ring[0]:
                    ring = segment[:-1] + ring
                elif segment[0] == ring[0]:
                    ring = list(reversed(segment))[:-1] + ring
                else:
                    continue
                pending.pop(index)
                joined = True
                break
            if not joined:
                break
        if ring[0] != ring[-1]:
            issues.append(f"{label}_ring_unclosed")
            continue
        if len(ring) < 4 or len(set(ring[:-1])) < 3:
            issues.append(f"{label}_ring_degenerate")
            continue
        rings.append(ring)
    return rings, issues


def _polygon_parts(geometry: BaseGeometry) -> list[Polygon]:
    if geometry.is_empty:
        return []
    if isinstance(geometry, Polygon):
        return [geometry]
    if isinstance(geometry, MultiPolygon):
        return list(geometry.geoms)
    return [part for part in getattr(geometry, "geoms", []) if isinstance(part, Polygon) and not part.is_empty]


def assemble_water_relation(members: Any) -> tuple[BaseGeometry | None, list[str]]:
    """从 Overpass relation.members 组装水体几何。

    返回 (Polygon/MultiPolygon | None, issues)。issues 为空且返回几何非空才可视为该 relation
    解析完整；调用方仍应根据响应层面的缺失统一判定整层 completeness。
    """
    issues: list[str] = []
    if not isinstance(members, list) or not members:
        return None, ["relation_missing_members"]
    outer_segments: list[list[Point2D]] = []
    inner_segments: list[list[Point2D]] = []
    for member in members:
        if not isinstance(member, dict):
            issues.append("relation_member_invalid")
            continue
        member_type = str(member.get("type") or "").lower()
        role = str(member.get("role") or "").lower()
        if member_type != "way" or role not in ("outer", "inner", ""):
            # multipolygon 中的 label/admin_centre 等非几何成员可忽略；非 way 的几何成员显式记录。
            if role in ("outer", "inner"):
                issues.append(f"relation_member_unsupported_type_{member_type or 'unknown'}")
            continue
        coords = _clean_segment(member.get("geometry"))
        if len(coords) < 2:
            issues.append(f"relation_member_missing_geometry_{role or 'outer'}")
            continue
        (inner_segments if role == "inner" else outer_segments).append(coords)
    if not outer_segments:
        issues.append("relation_no_outer_geometry")
        return None, issues
    outer_rings, outer_issues = _assemble_rings(outer_segments, "outer")
    inner_rings, inner_issues = _assemble_rings(inner_segments, "inner")
    issues.extend(outer_issues)
    issues.extend(inner_issues)

    outer_geoms: list[Polygon] = []
    for ring in outer_rings:
        polygon = Polygon(ring)
        if polygon.is_valid and polygon.area > 0:
            outer_geoms.append(polygon)
            continue
        repaired = make_valid(polygon)
        parts = [p for p in _polygon_parts(repaired) if p.is_valid and p.area > 0]
        if parts:
            outer_geoms.extend(parts)
            issues.append("outer_ring_invalid_repaired")
        else:
            issues.append("outer_ring_invalid")
    if not outer_geoms:
        issues.append("relation_no_valid_outer_polygon")
        return None, issues

    polygons: list[Polygon] = []
    for outer in outer_geoms:
        holes: list[Any] = []
        for ring in inner_rings:
            inner = Polygon(ring)
            if not inner.is_valid or inner.area <= 0:
                repaired = make_valid(inner)
                parts = _polygon_parts(repaired)
                if parts:
                    inner = parts[0]
                    issues.append("inner_ring_invalid_repaired")
                else:
                    issues.append("inner_ring_invalid")
                    continue
            if outer.contains(inner):
                holes.append(inner.exterior.coords)
            elif outer.intersects(inner):
                # inner 只部分落入 outer：不能当作完整孔洞，也不能忽略这个异常。
                issues.append("inner_ring_partially_outside_outer")
        with_holes = Polygon(outer.exterior.coords, holes)
        if with_holes.is_valid and with_holes.area > 0:
            polygons.append(with_holes)
        else:
            repaired = make_valid(with_holes)
            parts = [p for p in _polygon_parts(repaired) if p.is_valid and p.area > 0]
            if parts:
                polygons.extend(parts)
                issues.append("polygon_with_holes_invalid_repaired")
            else:
                issues.append("polygon_with_holes_invalid")
    if not polygons:
        return None, issues or ["relation_no_valid_polygon"]
    merged = unary_union(polygons)
    parts = _polygon_parts(merged)
    if not parts:
        return None, [*issues, "relation_union_not_polygonal"]
    geometry: BaseGeometry = parts[0] if len(parts) == 1 else MultiPolygon(parts)
    return geometry, issues


__all__ = ["assemble_water_relation"]
