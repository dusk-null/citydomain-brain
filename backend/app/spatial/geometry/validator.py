"""几何校验与标准化。

- 内部几何只允许 Polygon / MultiPolygon。
- 矩形（UI 绘制工具产物）必须转换为闭合 Polygon。
- 自相交等无效几何按明确策略 make_valid 修复并记录 repairOperations；无法修复则拒绝。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.validation import explain_validity

from app.spatial.coordinate.projection import metric_epsg_for_geometry, project_to_metric

MAX_VERTICES = 20000
MIN_AREA_SQUARE_METERS = 10.0
MAX_AREA_SQUARE_METERS = 2.0e12  # 约 200 万平方公里，防止异常超大输入


class GeometryValidationError(ValueError):
    """几何不合法（映射为 INVALID_GEOMETRY）。"""


@dataclass
class NormalizedGeometry:
    geometry: dict[str, Any]
    geometry_type: str
    repairs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    vertex_count: int = 0
    area_square_meters: float = 0.0
    metric_epsg: int = 32650
    centroid: tuple[float, float] = (0.0, 0.0)
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


def geojson_from_shape(geom: BaseGeometry) -> dict[str, Any]:
    from shapely.geometry import mapping

    return json.loads(json.dumps(mapping(geom)))


def shape_from_geojson(geometry: dict[str, Any]) -> BaseGeometry:
    try:
        return shape(geometry)
    except Exception as exc:  # noqa: BLE001
        raise GeometryValidationError(f"无法解析 GeoJSON 几何: {exc}") from exc


def _validate_positions(coords: Any, path: str = "coordinates") -> int:
    """递归校验坐标对并返回坐标点数量。"""
    if not isinstance(coords, (list, tuple)):
        raise GeometryValidationError(f"{path} 必须是坐标数组")
    if not coords:
        raise GeometryValidationError(f"{path} 不能为空")
    if isinstance(coords[0], (int, float)):
        if len(coords) < 2:
            raise GeometryValidationError(f"{path} 坐标至少需要经度、纬度两个数值")
        lng, lat = coords[0], coords[1]
        if isinstance(lng, bool) or isinstance(lat, bool) or not isinstance(lng, (int, float)) or not isinstance(lat, (int, float)):
            raise GeometryValidationError(f"{path} 坐标必须是数字")
        if not math.isfinite(float(lng)) or not math.isfinite(float(lat)):
            raise GeometryValidationError(f"{path} 坐标必须是有限数字")
        if not (-180.0 <= lng <= 180.0):
            raise GeometryValidationError(f"{path} 经度 {lng} 超出 [-180, 180]")
        if not (-90.0 <= lat <= 90.0):
            raise GeometryValidationError(f"{path} 纬度 {lat} 超出 [-90, 90]")
        return 1
    total = 0
    for i, item in enumerate(coords):
        total += _validate_positions(item, f"{path}[{i}]")
        if total > MAX_VERTICES:
            raise GeometryValidationError(f"顶点数超过上限 {MAX_VERTICES}")
    return total


def _extract_polygonal(geom: BaseGeometry) -> Polygon | MultiPolygon | None:
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom
    if geom.geom_type == "GeometryCollection":
        polys: list[Polygon] = []
        for part in geom.geoms:
            extracted = _extract_polygonal(part)
            if isinstance(extracted, Polygon):
                polys.append(extracted)
            elif isinstance(extracted, MultiPolygon):
                polys.extend(extracted.geoms)
        if not polys:
            return None
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return None


def _rings_for(geojson: dict[str, Any]) -> list[list[Any]]:
    if geojson.get("type") == "Polygon":
        return list(geojson.get("coordinates", []))
    if geojson.get("type") == "MultiPolygon":
        rings: list[list[Any]] = []
        for poly in geojson.get("coordinates", []):
            rings.extend(poly)
        return rings
    return []


def _rectangle_to_polygon(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """接受 [minx,miny,maxx,maxy] 或四角点列表，统一转为闭合 Polygon。"""
    repairs: list[str] = []
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        raise GeometryValidationError("Rectangle 需要 4 个角点或 [minx,miny,maxx,maxy]")
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw[:4]):
        minx, miny, maxx, maxy = (float(v) for v in raw[:4])
    else:
        points: list[tuple[float, float]] = []
        for item in raw:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                raise GeometryValidationError("Rectangle 角点格式不合法")
            points.append((float(item[0]), float(item[1])))
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    if maxx <= minx or maxy <= miny:
        raise GeometryValidationError("Rectangle 的宽度和高度必须大于 0")
    ring = [[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]
    repairs.append("Rectangle -> Polygon：矩形已转换为闭合多边形")
    return {"type": "Polygon", "coordinates": [ring]}, repairs


def normalize_geometry(geometry: dict[str, Any]) -> NormalizedGeometry:
    if not isinstance(geometry, dict):
        raise GeometryValidationError("geometry 必须是 GeoJSON 几何对象")
    geom_type = geometry.get("type")
    repairs: list[str] = []
    warnings: list[str] = []

    if geom_type == "Rectangle":
        geometry, repairs = _rectangle_to_polygon(geometry.get("coordinates"))
        geom_type = "Polygon"
    if geom_type not in ("Polygon", "MultiPolygon"):
        raise GeometryValidationError(f"不支持的几何类型: {geom_type}，仅允许 Polygon 或 MultiPolygon")

    coords = geometry.get("coordinates")
    vertex_count = _validate_positions(coords)
    if vertex_count > MAX_VERTICES:
        raise GeometryValidationError(f"顶点数 {vertex_count} 超过上限 {MAX_VERTICES}")

    # 检测未闭合环：Shapely 会自动闭合，但需要记录修复动作
    for ring in _rings_for(geometry):
        if ring and list(ring[0]) != list(ring[-1]):
            repairs.append("closed_ring：自动闭合未闭合的坐标环")
            break

    try:
        geom = shape(geometry)
    except Exception as exc:  # noqa: BLE001
        raise GeometryValidationError(f"无法解析 GeoJSON 几何: {exc}") from exc
    if geom.is_empty:
        raise GeometryValidationError("几何为空或面积为 0")

    if not geom.is_valid:
        reason = explain_validity(geom)
        from shapely.validation import make_valid

        fixed = _extract_polygonal(make_valid(geom))
        if fixed is None or fixed.is_empty:
            raise GeometryValidationError(f"几何无效且无法修复: {reason}")
        geom = fixed
        repairs.append(f"make_valid：修复无效几何（{reason}）")
        warnings.append("输入几何无效，已按 make_valid 修复；修复可能改变局部边界，请核对地图结果")

    # 面积检查放在修复之后：对称自相交的多边形修复前有符号面积可能恰好为 0
    if geom.is_empty or geom.area == 0:
        raise GeometryValidationError("几何为空或面积为 0")

    if isinstance(geom, MultiPolygon) and len(geom.geoms) == 1:
        geom = geom.geoms[0]

    projected, epsg = project_to_metric(geom)
    area_m2 = float(projected.area)
    if not math.isfinite(area_m2) or area_m2 < MIN_AREA_SQUARE_METERS:
        raise GeometryValidationError(f"区域面积过小（{area_m2:.2f} m²），至少需要 {MIN_AREA_SQUARE_METERS:g} m²")
    if area_m2 > MAX_AREA_SQUARE_METERS:
        raise GeometryValidationError(f"区域面积过大（{area_m2:.3e} m²），超过允许上限")

    normalized = geojson_from_shape(geom)
    centroid = geom.centroid
    minx, miny, maxx, maxy = geom.bounds
    return NormalizedGeometry(
        geometry=normalized,
        geometry_type=normalized["type"],
        repairs=repairs,
        warnings=warnings,
        vertex_count=vertex_count,
        area_square_meters=area_m2,
        metric_epsg=epsg,
        centroid=(float(centroid.x), float(centroid.y)),
        bbox=(float(minx), float(miny), float(maxx), float(maxy)),
    )


def validate_and_normalize_geometry(geojson: dict[str, Any]) -> dict[str, Any]:
    """兼容接口：只返回标准化后的 GeoJSON 几何。"""
    return normalize_geometry(geojson).geometry


def calculate_area_square_meters(geojson: dict[str, Any]) -> float:
    """WGS84 GeoJSON 在区域 UTM 米制投影下的面积（平方米）。"""
    geom = shape_from_geojson(geojson)
    projected, _ = project_to_metric(geom)
    return float(projected.area)


__all__ = [
    "GeometryValidationError",
    "NormalizedGeometry",
    "geojson_from_shape",
    "normalize_geometry",
    "shape_from_geojson",
    "validate_and_normalize_geometry",
    "calculate_area_square_meters",
    "metric_epsg_for_geometry",
]
