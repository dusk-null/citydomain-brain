"""空间数据标准化：GCJ→WGS、区域过滤、去重、裁剪与元数据测试。"""

from __future__ import annotations

from shapely.geometry import Polygon

from app.application.spatial_normalizer import SpatialNormalizer
from app.domain.dataset import UnifiedDataset
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84, wgs84_to_gcj02


def _region():
    return Polygon([(113.92, 22.52), (113.95, 22.52), (113.95, 22.54), (113.92, 22.54), (113.92, 22.52)])


def _poi_dataset(features, cs="GCJ02"):
    return UnifiedDataset(
        dataset_id="ds_test_poi",
        dataset_type="PHARMACY_POI",
        provider="AMAP",
        source_coordinate_system=cs,
        internal_crs=cs,
        feature_count=len(features),
        quality_status="GOOD",
        geojson={"type": "FeatureCollection", "features": features},
    )


def _point_feature(poi_id, lng, lat, name="测试药店"):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lng, lat]},
        "properties": {"poiId": poi_id, "name": name, "address": "测试地址"},
    }


def test_gcj_poi_is_converted_with_special_offset_and_filtered_by_region():
    inside_gcj = wgs84_to_gcj02(113.935, 22.53)
    outside_gcj = wgs84_to_gcj02(114.10, 22.60)
    ds = _poi_dataset(
        [
            _point_feature("p1", inside_gcj[0], inside_gcj[1], "区内药店"),
            _point_feature("p2", outside_gcj[0], outside_gcj[1], "区外药店"),
        ]
    )
    out = SpatialNormalizer().normalize_all({"pharmacies": ds}, _region())["pharmacies"]
    assert out.feature_count == 1
    coords = out.geojson["features"][0]["geometry"]["coordinates"]
    assert coords[0] == abs(coords[0])  # 明确是经度
    assert abs(coords[0] - 113.935) < 1e-5 and abs(coords[1] - 22.53) < 1e-5
    assert out.source_coordinate_system == "GCJ02"
    assert out.internal_crs == "EPSG:4326"
    assert any("GCJ02->WGS84" in t for t in out.transformation_applied)
    assert any("过滤" in t for t in out.transformation_applied)
    assert out.meta["removedOutsideRegion"] == 1
    assert out.clip_applied is True
    # 不能双重偏移：输出坐标必须接近原始 WGS，而不是 GCJ
    assert abs(coords[0] - inside_gcj[0]) > 1e-4


def test_wgs84_input_is_not_offset_again():
    ds = _poi_dataset([_point_feature("p1", 113.935, 22.53)], cs="WGS84")
    out = SpatialNormalizer().normalize_all({"pharmacies": ds}, _region())["pharmacies"]
    coords = out.geojson["features"][0]["geometry"]["coordinates"]
    assert coords == [113.935, 22.53]
    assert not any("GCJ02->WGS84" in t for t in out.transformation_applied)


def test_duplicate_pois_are_removed_and_recorded():
    p = wgs84_to_gcj02(113.935, 22.53)
    ds = _poi_dataset([_point_feature("p1", *p), _point_feature("p1", *p), _point_feature("p2", *wgs84_to_gcj02(113.94, 22.53))])
    out = SpatialNormalizer().normalize_all({"pharmacies": ds}, _region())["pharmacies"]
    assert out.feature_count == 2
    assert out.meta["removedDuplicates"] == 1
    assert any("去重" in w for w in out.warnings)


def test_poi_unknown_coordinate_system_stops_processing():
    ds = _poi_dataset([_point_feature("p1", 113.935, 22.53)], cs="BD09")
    try:
        SpatialNormalizer().normalize_all({"pharmacies": ds}, _region())
        raise AssertionError("unknown coordinate system should fail")
    except Exception as exc:  # AppError
        assert getattr(exc, "code", None) == "UNSUPPORTED_COORDINATE_SYSTEM"


def test_line_layer_is_clipped_to_region_and_metadata_recorded():
    road = {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[113.90, 22.53], [113.96, 22.53]]},
        "properties": {"name": "跨区道路", "highway": "primary"},
    }
    outside = {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[114.0, 22.6], [114.1, 22.6]]},
        "properties": {"name": "区外道路", "highway": "primary"},
    }
    ds = UnifiedDataset(
        dataset_id="ds_test_road",
        dataset_type="ROAD",
        provider="OSM",
        source_coordinate_system="WGS84",
        feature_count=2,
        quality_status="GOOD",
        geojson={"type": "FeatureCollection", "features": [road, outside]},
    )
    out = SpatialNormalizer().normalize_all({"roads": ds}, _region())["roads"]
    assert out.feature_count == 1
    assert out.meta["removedByClip"] == 1
    coords = out.geojson["features"][0]["geometry"]["coordinates"]
    xs = [pt[0] for pt in coords]
    assert min(xs) >= 113.92 - 1e-9 and max(xs) <= 113.95 + 1e-9
    assert any("裁剪" in t for t in out.transformation_applied)
    assert any("裁剪" in w for w in out.warnings)


def test_empty_dataset_after_normalization_marks_insufficient():
    ds = _poi_dataset([_point_feature("p1", *wgs84_to_gcj02(114.10, 22.60))])
    out = SpatialNormalizer().normalize_all({"pharmacies": ds}, _region())["pharmacies"]
    assert out.feature_count == 0
    assert out.quality_status == "INSUFFICIENT"
    assert out.warnings


def test_gcj02_helper_matches_transformer_direction():
    # 确保测试与实现方向一致：WGS -> GCJ 后再 GCJ -> WGS 回到原值
    w = (113.935, 22.53)
    g = wgs84_to_gcj02(*w)
    back = gcj02_to_wgs84(*g)
    assert abs(back[0] - w[0]) < 1e-7 and abs(back[1] - w[1]) < 1e-7
    assert abs(g[0] - w[0]) > 1e-4
