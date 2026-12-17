"""几何校验、矩形转换与修复策略测试。"""

from __future__ import annotations

import pytest

from app.spatial.geometry.validator import (
    MAX_VERTICES,
    GeometryValidationError,
    calculate_area_square_meters,
    normalize_geometry,
    validate_and_normalize_geometry,
)


def _square(x0=113.9, y0=22.5, dx=0.01, dy=0.01):
    return {
        "type": "Polygon",
        "coordinates": [[[x0, y0], [x0 + dx, y0], [x0 + dx, y0 + dy], [x0, y0 + dy], [x0, y0]]],
    }


def test_valid_polygon_area_in_square_meters():
    result = normalize_geometry(_square())
    assert result.geometry_type == "Polygon"
    assert result.repairs == []
    assert 1_000_000 < result.area_square_meters < 1_300_000
    assert result.metric_epsg == 32649
    assert 113.9 < result.centroid[0] < 113.91
    assert calculate_area_square_meters(result.geometry) == pytest.approx(result.area_square_meters, rel=1e-9)


def test_rectangle_flat_and_corner_list_convert_to_polygon():
    flat = {"type": "Rectangle", "coordinates": [113.9, 22.5, 113.91, 22.51]}
    result = normalize_geometry(flat)
    assert result.geometry_type == "Polygon"
    assert result.geometry["type"] == "Polygon"
    ring = result.geometry["coordinates"][0]
    assert len(ring) == 5 and ring[0] == ring[-1]
    assert any("Rectangle -> Polygon" in r for r in result.repairs)

    corners = {
        "type": "Rectangle",
        "coordinates": [[113.9, 22.5], [113.91, 22.5], [113.91, 22.51], [113.9, 22.51]],
    }
    result2 = normalize_geometry(corners)
    assert result2.geometry_type == "Polygon"
    assert result2.area_square_meters == pytest.approx(result.area_square_meters, rel=1e-6)


def test_unclosed_ring_is_closed_and_recorded():
    geom = {"type": "Polygon", "coordinates": [[[113.9, 22.5], [113.91, 22.5], [113.91, 22.51], [113.9, 22.51]]]}
    result = normalize_geometry(geom)
    ring = result.geometry["coordinates"][0]
    assert ring[0] == ring[-1]
    assert any("closed_ring" in r for r in result.repairs)


def test_self_intersection_repaired_with_recorded_operation():
    bowtie = {"type": "Polygon", "coordinates": [[[113.90, 22.50], [113.92, 22.52], [113.92, 22.50], [113.90, 22.52], [113.90, 22.50]]]}
    result = normalize_geometry(bowtie)
    assert result.geometry_type in ("Polygon", "MultiPolygon")
    assert any("make_valid" in r for r in result.repairs)
    assert result.warnings and "修复" in result.warnings[0]
    # 修复后面积为原外接矩形的一半（8 字形被拆为两个三角形，各占一半）
    assert result.area_square_meters == pytest.approx(calculate_area_square_meters(_square(113.90, 22.50, 0.02, 0.02)) * 0.5, rel=1e-3)


def test_multipolygon_supported():
    multi = {
        "type": "MultiPolygon",
        "coordinates": [
            [[[113.90, 22.50], [113.905, 22.50], [113.905, 22.505], [113.90, 22.505], [113.90, 22.50]]],
            [[[113.91, 22.51], [113.915, 22.51], [113.915, 22.515], [113.91, 22.515], [113.91, 22.51]]],
        ],
    }
    result = normalize_geometry(multi)
    assert result.geometry_type == "MultiPolygon"


@pytest.mark.parametrize(
    "geom",
    [
        {"type": "Point", "coordinates": [113.9, 22.5]},
        {"type": "LineString", "coordinates": [[113.9, 22.5], [113.91, 22.51]]},
        {"type": "Polygon", "coordinates": []},
        {"type": "Polygon", "coordinates": [[[181, 22.5], [113.91, 22.5], [113.91, 22.51], [181, 22.5]]]},
        {"type": "Polygon", "coordinates": [[[113.9, 95], [113.91, 22.5], [113.91, 22.51], [113.9, 95]]]},
        {"type": "Polygon", "coordinates": [[[113.9, "x"], [113.91, 22.5], [113.91, 22.51], [113.9, 22.5]]]},
    ],
)
def test_invalid_geometry_types_and_coordinates_rejected(geom):
    with pytest.raises(GeometryValidationError):
        normalize_geometry(geom)


def test_tiny_area_rejected():
    with pytest.raises(GeometryValidationError, match="面积过小"):
        normalize_geometry(_square(113.9, 22.5, dx=0.000001, dy=0.000001))


def test_vertex_limit_rejected():
    n = MAX_VERTICES // 2 + 5
    ring = [[113.9 + 0.001 * (i % 100), 22.5 + 0.001 * (i // 100)] for i in range(n)]
    ring = [[113.9, 22.5], [113.9 + 0.01, 22.5], [113.9 + 0.01, 22.51], [113.9, 22.51]]
    # 通过第一个环包含超过上限的顶点（重复点使几何仍可解析，但应在顶点数检查时拒绝）
    ring = [[113.9, 22.5], [113.91, 22.5]] + [[113.905, 22.505]] * (MAX_VERTICES + 1) + [[113.91, 22.51], [113.9, 22.51], [113.9, 22.5]]
    with pytest.raises(GeometryValidationError, match="超过上限"):
        normalize_geometry({"type": "Polygon", "coordinates": [ring]})


def test_compatibility_wrapper_returns_geojson():
    res = validate_and_normalize_geometry(_square())
    assert res["type"] == "Polygon"
    assert "coordinates" in res
