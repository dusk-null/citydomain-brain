"""第五阶段可信度回归：Mock需求标识、OSM缓存TTL、网络不可用判定、几何修复披露、AMap合并质量。"""

from __future__ import annotations

import math
import time

import pytest
from shapely.geometry import Polygon

from app.application.map_data_service import MapDataService
from app.application.spatial_normalizer import SpatialNormalizer
from app.domain.dataset import UnifiedDataset
from app.providers.osm.client import OsmProvider
from app.spatial.accessibility.network import build_network_covering_matrix
from app.spatial.coordinate.projection import project_to_metric
from app.spatial.coverage.euclidean import analyze_euclidean_coverage
from app.spatial.demand.proxy import generate_demand_grid
from tests.conftest import make_settings


def _poly(lng0=113.90, lat0=22.50, dx=0.02, dy=0.02):
    return Polygon([(lng0, lat0), (lng0 + dx, lat0), (lng0 + dx, lat0 + dy), (lng0, lat0 + dy), (lng0, lat0)])


def _feature(poi_id, lng, lat, name="药店"):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lng, lat]},
        "properties": {"poiId": poi_id, "name": name},
    }


def _dataset(dataset_type, provider, features, *, quality="GOOD", source_cs="WGS84", warnings=None, meta=None):
    return UnifiedDataset(
        dataset_id=f"ds_test_{provider.lower()}_{dataset_type.lower()}",
        dataset_type=dataset_type,
        provider=provider,
        source_coordinate_system=source_cs,
        feature_count=len(features),
        quality_status=quality,
        warnings=list(warnings or []),
        meta=dict(meta or {}),
        geojson={"type": "FeatureCollection", "features": features},
    )


def test_mock_demand_anchor_label_is_explicitly_mock_not_real_amap():
    grid = generate_demand_grid(
        _poly(),
        spacing_meters=500,
        max_points=100,
        anchors_lnglat=[(113.905, 22.505), (113.91, 22.51)],
        anchor_source_label="MOCK 演示需求锚点密度代理（模拟生成，非真实数据、非人口数据）",
    )
    assert grid.anchor_count == 2 and grid.basis == "ANCHOR_POI_DENSITY_PROXY"
    assert "MOCK" in grid.basis_label and "AMap" not in grid.basis_label
    assert grid.total_weight > 0


def test_osm_cache_ttl_and_bounded_size():
    provider = OsmProvider(make_settings())
    provider.cache_ttl_seconds = 0.01
    provider.cache_max_entries = 2
    key_a = (113.9, 22.5, 113.91, 22.51)
    key_b = (113.91, 22.5, 113.92, 22.51)
    key_c = (113.92, 22.5, 113.93, 22.51)
    provider._cache_set(key_a, {"roads": None})  # noqa: SLF001
    assert provider._cache_get(key_a) == {"roads": None}  # noqa: SLF001
    time.sleep(0.02)
    assert provider._cache_get(key_a) is None  # noqa: SLF001
    provider.cache_ttl_seconds = 60.0
    provider._cache_set(key_a, {"roads": "a"})  # noqa: SLF001
    provider._cache_set(key_b, {"roads": "b"})  # noqa: SLF001
    provider._cache_set(key_c, {"roads": "c"})  # noqa: SLF001
    assert len(provider._online_cache) == 2  # noqa: SLF001
    assert provider._cache_get(key_a) is None  # noqa: SLF001
    assert provider._cache_get(key_c) == {"roads": "c"}  # noqa: SLF001


def _road_geojson():
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[113.90, 22.53], [113.91, 22.53]]},
                "properties": {"highway": "primary"},
            }
        ],
    }


def test_network_mclp_matrix_marks_unavailable_when_no_snapped_candidate():
    matrix = build_network_covering_matrix(
        roads_geojson=_road_geojson(),
        epsg=32650,
        demand_xy=[(500000.0, 2490000.0)],
        facility_xy=[],
        candidate_xy=[(10.0, 10.0)],
        candidate_indices=[0],
        threshold_meters=500.0,
        max_snap_meters=10.0,
    )
    assert matrix["available"] is False and matrix["status"] == "NO_SNAPPED_CANDIDATE"
    assert matrix["snappedCandidateCount"] == 0 and matrix["coverLinkCount"] == 0
    assert matrix["warnings"]


def test_network_mclp_matrix_marks_unavailable_when_no_coverage_links():
    from pyproj import Transformer

    tr = Transformer.from_crs("EPSG:4326", "EPSG:32650", always_xy=True)
    c_xy = tr.transform(113.90, 22.53)
    d_xy = tr.transform(113.91, 22.53)
    matrix = build_network_covering_matrix(
        roads_geojson=_road_geojson(),
        epsg=32650,
        demand_xy=[d_xy],
        facility_xy=[],
        candidate_xy=[c_xy],
        candidate_indices=[0],
        threshold_meters=1.0,
        max_snap_meters=50.0,
    )
    assert matrix["snappedCandidateCount"] == 1
    assert matrix["coverLinkCount"] == 0
    assert matrix["available"] is False and matrix["status"] == "NO_COVERAGE_LINK"


def test_normalizer_records_make_valid_repair_and_rejects_nonfinite_poi():
    bowtie = {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[113.90, 22.50], [113.92, 22.52], [113.92, 22.50], [113.90, 22.52], [113.90, 22.50]]],
        },
        "properties": {"name": "invalid water", "kind": "water_area"},
    }
    water = _dataset("WATERWAY", "OSM", [bowtie])
    normalized = SpatialNormalizer().normalize_all({"waterways": water}, _poly(113.90, 22.50, 0.03, 0.03))["waterways"]
    assert normalized.feature_count == 1
    assert normalized.meta["repairedInvalidGeometry"] == 1
    assert any("make_valid" in warning for warning in normalized.warnings)
    assert normalized.geojson["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")

    points = _dataset(
        "PHARMACY_POI",
        "AMAP",
        [_feature("ok", 113.91, 22.51), _feature("nan", math.nan, 22.51), _feature("range", 181.0, 22.51)],
        source_cs="WGS84",
    )
    out = SpatialNormalizer().normalize_all({"pharmacies": points}, _poly(113.90, 22.50, 0.03, 0.03))["pharmacies"]
    assert out.feature_count == 1 and out.meta["skippedInvalid"] == 2


def test_amap_merged_poi_quality_preserves_worst_source_and_truncation():
    good = _dataset("PHARMACY_POI", "AMAP", [_feature("p1", 113.91, 22.51)], meta={"truncated": False})
    bad = _dataset(
        "PHARMACY_POI",
        "AMAP",
        [_feature("p2", 113.92, 22.51)],
        quality="DEGRADED",
        warnings=["分页上限，结果可能不完整"],
        meta={"truncated": True},
    )
    merged = MapDataService._merge_poi_datasets([good, bad], dataset_type="PHARMACY_POI")
    assert merged.feature_count == 2
    assert merged.quality_status == "DEGRADED"
    assert merged.meta["truncatedAny"] is True
    assert merged.meta["sourceDatasetIds"] == [good.dataset_id, bad.dataset_id]
    assert merged.meta["sourceQualities"] == ["GOOD", "DEGRADED"]
    assert any("分页" in warning for warning in merged.warnings)

    only_good = MapDataService._merge_poi_datasets([good], dataset_type="PHARMACY_POI")
    assert only_good.quality_status == "GOOD"


def test_coverage_union_does_not_double_count_duplicates_and_respects_hole():
    shell = [(113.90, 22.50), (113.96, 22.50), (113.96, 22.56), (113.90, 22.56), (113.90, 22.50)]
    hole = [(113.94, 22.53), (113.95, 22.53), (113.95, 22.54), (113.94, 22.54), (113.94, 22.53)]
    region = Polygon(shell, [hole])
    one = analyze_euclidean_coverage(region, [(113.93, 22.53)], 1500.0, buffer_resolution=32)
    two = analyze_euclidean_coverage(region, [(113.93, 22.53), (113.93, 22.53)], 1500.0, buffer_resolution=32)
    assert one.facility_count == 1 and two.facility_count == 2
    assert two.covered_area_square_meters == pytest.approx(one.covered_area_square_meters, rel=1e-9)
    assert two.area_coverage_ratio == pytest.approx(one.area_coverage_ratio, rel=1e-9)
    hole_metric, _ = project_to_metric(Polygon(hole), one.metric_epsg)
    assert one.coverage_metric.intersection(hole_metric).area == pytest.approx(0.0, abs=1e-6)
    assert one.area_coverage_ratio < 1.0


def test_normalizer_keeps_walking_crossings_points_and_clips_outside_region():
    inside = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [113.91, 22.51]}, "properties": {"crossing": "traffic_signals"}}
    outside = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [114.20, 23.20]}, "properties": {"crossing": "zebra"}}
    crossings = _dataset("WALKING_CROSSING", "OSM", [inside, outside])
    normalized = SpatialNormalizer().normalize_all({"walking_crossings": crossings}, _poly(113.90, 22.50, 0.03, 0.03))["walking_crossings"]
    assert normalized.feature_count == 1
    assert normalized.geojson["features"][0]["geometry"]["type"] == "Point"
    assert normalized.geojson["features"][0]["properties"]["crossing"] == "traffic_signals"
    assert normalized.meta["removedByClip"] == 1

    barrier_feature = {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[113.91, 22.505], [113.91, 22.515]]},
        "properties": {"kind": "railway", "railway": "rail"},
    }
    barriers = _dataset("WALKING_BARRIER", "OSM", [barrier_feature])
    normalized_barriers = SpatialNormalizer().normalize_all({"walking_barriers": barriers}, _poly(113.90, 22.50, 0.03, 0.03))["walking_barriers"]
    assert normalized_barriers.feature_count == 1 and normalized_barriers.geojson["features"][0]["geometry"]["type"] == "LineString"
