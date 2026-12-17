"""坐标转换与投影测试。"""

from __future__ import annotations

import math

import pytest
from pyproj import Geod
from shapely.geometry import Point, Polygon
from shapely.ops import transform as shapely_transform

from app.spatial.coordinate.gcj02 import (
    gcj02_to_wgs84,
    out_of_china,
    transform_gcj02_to_wgs84,
    transform_wgs84_to_gcj02,
    wgs84_to_gcj02,
)
from app.spatial.coordinate.projection import project_to_metric, unproject_from_metric, utm_epsg_for_lonlat

SAMPLE = [(113.93, 22.53), (116.3975, 39.9087), (121.4737, 31.2304)]
GEOD = Geod(ellps="WGS84")


def _dist_m(lon1, lat1, lon2, lat2):
    _, _, dist = GEOD.inv(lon1, lat1, lon2, lat2)
    return abs(dist)


@pytest.mark.parametrize(("lon", "lat"), SAMPLE)
def test_roundtrip_within_one_meter(lon, lat):
    g_lon, g_lat = wgs84_to_gcj02(lon, lat)
    w_lon, w_lat = gcj02_to_wgs84(g_lon, g_lat)
    assert _dist_m(lon, lat, w_lon, w_lat) < 1.0


@pytest.mark.parametrize(("lon", "lat"), SAMPLE)
def test_offset_is_significant_and_reversible_direction(lon, lat):
    g_lon, g_lat = wgs84_to_gcj02(lon, lat)
    assert 100 < _dist_m(lon, lat, g_lon, g_lat) < 1000
    # 反方向：对 GCJ 点直接 wgs84_to_gcj02 会继续偏移（不是幂等），防止重复施加偏移
    g2_lon, g2_lat = wgs84_to_gcj02(g_lon, g_lat)
    assert _dist_m(g_lon, g_lat, g2_lon, g2_lat) > 50


def test_repeated_calls_are_deterministic_and_not_double_applied():
    p = (113.93, 22.53)
    assert wgs84_to_gcj02(*p) == wgs84_to_gcj02(*p)
    g = wgs84_to_gcj02(*p)
    w = gcj02_to_wgs84(*g)
    # 已转换后的 WGS84 坐标再转 GCJ 会回到同一 GCJ 点（不会在已转换数据上累积偏移）
    assert wgs84_to_gcj02(*w) == pytest.approx(g, abs=1e-9)


def test_outside_china_unchanged():
    assert out_of_china(2.3522, 48.8566)
    assert wgs84_to_gcj02(2.3522, 48.8566) == (2.3522, 48.8566)
    assert gcj02_to_wgs84(2.3522, 48.8566) == (2.3522, 48.8566)


def test_shapely_transform_applies_to_every_coordinate_of_polygon():
    poly = Polygon([(113.92, 22.52), (113.95, 22.52), (113.95, 22.54), (113.92, 22.54)])
    gcj = shapely_transform(transform_wgs84_to_gcj02, poly)
    back = shapely_transform(transform_gcj02_to_wgs84, gcj)
    assert back.bounds == pytest.approx(poly.bounds, abs=1e-8)
    for (x1, y1), (x2, y2) in zip(list(back.exterior.coords), list(poly.exterior.coords), strict=True):
        assert _dist_m(x1, y1, x2, y2) < 1.0


def test_utm_zone_selection_shenzhen():
    assert utm_epsg_for_lonlat(113.93, 22.53) == 32649
    assert utm_epsg_for_lonlat(-74.0, 40.7) == 32618
    assert utm_epsg_for_lonlat(151.2, -33.9) == 32756


def test_projection_area_and_buffer_in_meters_not_degrees():
    radius = 1000.0
    # 在经纬度上直接 buffer(1000) 会产生约 1000 度的巨大错误几何；必须投影后计算
    wrong = Point(113.93, 22.53).buffer(radius)
    assert wrong.area > 1e6  # 平方度，明显错误
    point_wgs = Point(113.93, 22.53)
    point_metric, epsg = project_to_metric(point_wgs)
    assert epsg == 32649
    circle_metric = point_metric.buffer(radius, quad_segs=64)
    expected = math.pi * radius**2
    assert circle_metric.area == pytest.approx(expected, rel=0.002)
    back = unproject_from_metric(circle_metric, epsg)
    assert 0.017 < (back.bounds[2] - back.bounds[0]) < 0.020
    assert 0.017 < (back.bounds[3] - back.bounds[1]) < 0.020
    assert back.contains(point_wgs)
