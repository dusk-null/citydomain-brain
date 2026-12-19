"""P1-3：OSM multipolygon relation 水体组装的几何/错误处理边界。"""

from __future__ import annotations

from shapely.geometry import Point

from app.spatial.geometry.multipolygon import assemble_water_relation


def _ring(minx: float, miny: float, maxx: float, maxy: float) -> list[dict[str, float]]:
    return [
        {"lon": minx, "lat": miny},
        {"lon": maxx, "lat": miny},
        {"lon": maxx, "lat": maxy},
        {"lon": minx, "lat": maxy},
        {"lon": minx, "lat": miny},
    ]


def _way(points: list[dict[str, float]], role: str = "outer", ref: int = 1) -> dict:
    return {"type": "way", "ref": ref, "role": role, "geometry": points}


def test_relation_with_multiple_outer_rings_produces_multipolygon():
    geometry, issues = assemble_water_relation([_way(_ring(0, 0, 1, 1), ref=1), _way(_ring(2, 0, 3, 1), ref=2)])
    assert issues == []
    assert geometry is not None and geometry.geom_type == "MultiPolygon"
    assert len(geometry.geoms) == 2
    assert geometry.area > 1.9


def test_relation_inner_ring_becomes_hole_not_main_water_body():
    geometry, issues = assemble_water_relation([_way(_ring(0, 0, 4, 4), "outer", 1), _way(_ring(1, 1, 2, 2), "inner", 2)])
    assert issues == []
    assert geometry is not None and geometry.geom_type == "Polygon"
    assert len(geometry.interiors) == 1
    assert abs(geometry.area - 15.0) < 1e-6
    # 岛（inner）不在水体主体内部；外环的内部仍在排除范围内
    assert not geometry.covers(Point(1.5, 1.5))
    assert geometry.covers(Point(0.5, 0.5))


def test_inner_ring_is_assigned_to_the_containing_outer_only():
    geometry, issues = assemble_water_relation(
        [
            _way(_ring(0, 0, 4, 4), "outer", 1),
            _way(_ring(10, 0, 14, 4), "outer", 2),
            _way(_ring(11, 1, 12, 2), "inner", 3),
        ]
    )
    assert issues == []
    assert geometry is not None and geometry.geom_type == "MultiPolygon"
    parts = sorted(geometry.geoms, key=lambda g: g.area)
    assert len(parts[0].interiors) == 1 and len(parts[1].interiors) == 0


def test_missing_member_geometry_is_reported_not_silently_ignored():
    geometry, issues = assemble_water_relation(
        [
            _way(_ring(0, 0, 1, 1), "outer", 1),
            {"type": "way", "ref": 2, "role": "outer"},
        ]
    )
    assert geometry is not None
    assert any("missing_geometry_outer" in issue for issue in issues)


def test_empty_or_missing_members_are_reported():
    geometry, issues = assemble_water_relation([])
    assert geometry is None and "relation_missing_members" in issues
    geometry2, issues2 = assemble_water_relation([{"type": "node", "role": "label", "lat": 1, "lon": 1}])
    assert geometry2 is None and any("no_outer_geometry" in issue for issue in issues2)


def test_unclosed_outer_ring_is_reported_and_not_returned_as_fake_polygon():
    open_ways = [
        _way([{"lon": 0, "lat": 0}, {"lon": 1, "lat": 0}], "outer", 1),
        _way([{"lon": 1, "lat": 0}, {"lon": 1, "lat": 1}], "outer", 2),
    ]
    geometry, issues = assemble_water_relation(open_ways)
    assert geometry is None
    assert any("outer_ring_unclosed" in issue for issue in issues)


def test_invalid_self_intersecting_ring_is_repaired_or_rejected_with_issue():
    bowtie = [
        {"lon": 0, "lat": 0},
        {"lon": 1, "lat": 1},
        {"lon": 1, "lat": 0},
        {"lon": 0, "lat": 1},
        {"lon": 0, "lat": 0},
    ]
    geometry, issues = assemble_water_relation([_way(bowtie, "outer", 1)])
    assert issues, "invalid ring must not be silently accepted"
    if geometry is not None:
        assert geometry.is_valid and geometry.area > 0
        assert any("repaired" in issue for issue in issues)


def test_multiple_members_are_joined_even_when_reversed_or_out_of_order():
    ring = _ring(0, 0, 2, 2)
    # 把环拆成两段并反向/调换顺序
    first = [_way(ring[2:5], "outer", 1)]
    second = [_way(list(reversed(ring[0:3])), "outer", 2)]
    geometry, issues = assemble_water_relation(first + second)
    assert issues == []
    assert geometry is not None and geometry.area > 3.9
