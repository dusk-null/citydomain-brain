"""欧氏距离覆盖分析测试。"""

from __future__ import annotations

import math

import pytest
from shapely.geometry import Polygon

from app.spatial.coverage.euclidean import CoverageError, analyze_euclidean_coverage, coverage_layers_wgs84


def _region():
    return Polygon([(113.90, 22.50), (113.93, 22.50), (113.93, 22.53), (113.90, 22.53), (113.90, 22.50)])


def test_single_facility_coverage_matches_circle_area_within_region():
    region = _region()
    result = analyze_euclidean_coverage(region, [(113.915, 22.515)], 1000.0, buffer_resolution=32)
    assert result.facility_count == 1
    # 区域约 3km×3.3km，半径 1km 的圆应完全位于区域内
    assert result.covered_area_square_meters == pytest.approx(math.pi * 1000**2, rel=0.005)
    assert result.uncovered_area_square_meters == pytest.approx(result.region_area_square_meters - result.covered_area_square_meters, rel=1e-6)
    assert 0 < result.area_coverage_ratio < 1
    assert result.area_coverage_ratio == pytest.approx(result.covered_area_square_meters / result.region_area_square_meters, rel=1e-9)
    metrics = result.metrics()
    assert metrics["distanceType"] == "EUCLIDEAN"
    assert metrics["algorithmName"] == "EUCLIDEAN_BUFFER_UNION"
    assert "population" not in " ".join(metrics.keys()).lower()
    # 几何：覆盖区+未覆盖区面积接近区域面积
    assert result.coverage_metric.area + result.uncovered_metric.area == pytest.approx(result.region_area_square_meters, rel=1e-6)
    cov_wgs, uncov_wgs = coverage_layers_wgs84(result)
    assert cov_wgs.geom_type in ("Polygon", "MultiPolygon")
    assert uncov_wgs.geom_type in ("Polygon", "MultiPolygon")


def test_no_facilities_means_zero_coverage_and_full_uncovered():
    region = _region()
    result = analyze_euclidean_coverage(region, [], 800.0)
    assert result.facility_count == 0
    assert result.area_coverage_ratio == 0.0
    assert result.covered_area_square_meters == 0.0
    assert result.uncovered_area_square_meters == pytest.approx(result.region_area_square_meters)
    assert result.uncovered_metric.area == pytest.approx(result.region_area_square_meters, rel=1e-6)


def test_facility_outside_region_can_still_cover_boundary():
    region = _region()
    # 区域外右侧 200m 的药店，半径 500m 会覆盖区域右边缘
    outside = (113.93 + 0.0005, 22.515)
    result = analyze_euclidean_coverage(region, [outside], 500.0)
    assert result.facility_count == 1
    assert 0 < result.area_coverage_ratio < 0.2
    assert result.covered_area_square_meters == pytest.approx(result.coverage_metric.area, rel=1e-6)


def test_larger_threshold_increases_or_keeps_coverage():
    region = _region()
    small = analyze_euclidean_coverage(region, [(113.915, 22.515)], 500.0)
    large = analyze_euclidean_coverage(region, [(113.915, 22.515)], 1200.0)
    assert large.covered_area_square_meters > small.covered_area_square_meters
    assert 0.0 <= small.area_coverage_ratio <= large.area_coverage_ratio <= 1.0


def test_invalid_threshold_rejected():
    with pytest.raises(CoverageError):
        analyze_euclidean_coverage(_region(), [], 0)


def test_cancel_check_is_called():
    calls = []

    def cancel():
        calls.append(1)

    analyze_euclidean_coverage(_region(), [(113.915, 22.515)], 500.0, check_cancel=cancel)
    assert calls
