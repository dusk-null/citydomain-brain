"""Provider 单元测试（可控 fake，不访问网络）与可选的本地 PBF 集成测试。"""

from __future__ import annotations

import os

import pytest
from shapely.geometry import Point, Polygon, shape

from app.core.exceptions import AppError
from app.providers.amap.client import AmapProvider
from app.providers.mock.provider import MockDataProvider
from app.providers.osm.client import OsmProvider
from tests.conftest import make_settings


def _amap(settings=None):
    return AmapProvider(settings or make_settings())


def test_amap_missing_key_fails_explicitly_not_mock():
    provider = _amap()
    for call in (lambda: provider.geocode("深圳大学", "深圳市"), lambda: provider.fetch_pois("药店", (113.9, 22.5, 113.95, 22.55))):
        with pytest.raises(AppError) as info:
            call()
        assert info.value.code == "DATA_PROVIDER_ERROR"
        assert info.value.details.get("provider") == "AMAP"


def test_amap_geocode_parsing_via_fake_transport():
    provider = _amap()
    provider._get = lambda path, params: {
        "status": "1",
        "geocodes": [
            {
                "location": "113.930478,22.533191",
                "formatted_address": "广东省深圳市南山区深圳大学",
                "adcode": "440305",
                "city": "深圳市",
                "district": "南山区",
                "level": "兴趣点",
            }
        ],
    }
    result = provider.geocode("深圳大学", "深圳市")
    assert result.longitude == pytest.approx(113.930478)
    assert result.latitude == pytest.approx(22.533191)
    assert result.coordinateSystem == "GCJ02"
    assert result.provider == "AMAP"
    assert result.formattedAddress.startswith("广东省深圳市")
    assert result.api_dump()["coordinateSystem"] == "GCJ02"


def test_amap_geocode_empty_is_region_not_found():
    provider = _amap()
    provider._get = lambda path, params: {"status": "1", "geocodes": []}
    with pytest.raises(AppError) as info:
        provider.geocode("不存在的地方")
    assert info.value.code == "REGION_NOT_FOUND"
    assert info.value.status_code == 404


def _poi(index: int, lng: float, lat: float):
    return {
        "id": f"poi_{index}",
        "name": f"药店{index}",
        "location": f"{lng},{lat}",
        "address": "测试地址",
        "type": "医疗保健服务;药房",
        "typecode": "090601",
        "adname": "南山区",
        "cityname": "深圳市",
        "pname": "广东省",
    }


def test_amap_poi_pagination_and_metadata():
    provider = _amap()
    pages = {1: [_poi(i, 113.9 + i * 0.0001, 22.53) for i in range(25)], 2: [_poi(25 + i, 113.9 + i * 0.0001, 22.53) for i in range(3)]}
    calls = []

    def fake_get(path, params):
        calls.append((path, params["page"], params["keywords"]))
        return {"status": "1", "count": "28", "pois": pages.get(params["page"], [])}

    provider._get = fake_get
    ds = provider.fetch_pois("药店", (113.87, 22.47, 114.01, 22.56), max_pages=10)
    assert ds.provider == "AMAP"
    assert ds.source_coordinate_system == "GCJ02"
    assert ds.data_mode == "REAL"
    assert ds.feature_count == 28
    assert ds.quality_status == "GOOD"
    assert ds.meta["apiTotalCount"] == 28
    assert ds.meta["truncated"] is False
    assert len(calls) == 2
    assert calls[0][0] == "/place/polygon"
    feature = ds.geojson["features"][0]
    assert feature["geometry"]["type"] == "Point"
    assert feature["properties"]["poiId"] == "poi_0"
    assert ds.license_metadata.get("attribution") == "高德地图"


def test_amap_poi_truncation_marks_degraded_warning():
    provider = _amap()
    provider._get = lambda path, params: {"status": "1", "count": "100", "pois": [_poi(i, 113.9, 22.53) for i in range(25)]}
    ds = provider.fetch_pois("药店", (113.9, 22.5, 113.95, 22.55), max_pages=1)
    assert ds.feature_count == 25
    assert ds.quality_status == "DEGRADED"
    assert ds.meta["truncated"] is True
    assert any("分页上限" in w for w in ds.warnings)


def test_amap_poi_empty_marks_insufficient():
    provider = _amap()
    provider._get = lambda path, params: {"status": "1", "count": "0", "pois": []}
    ds = provider.fetch_pois("药店", (113.9, 22.5, 113.95, 22.55))
    assert ds.feature_count == 0
    assert ds.quality_status == "INSUFFICIENT"
    assert ds.warnings


def test_amap_district_disambiguates_same_name_by_city():
    provider = _amap()
    shenzhen_polyline = "113.90,22.50;113.96,22.50;113.96,22.56;113.90,22.56;113.90,22.50"
    hegang_polyline = "130.25,47.30;130.32,47.30;130.32,47.35;130.25,47.35;130.25,47.30"

    def fake_get(path, params):
        assert path == "/config/district"
        if params["subdistrict"] == 1:
            return {"status": "1", "districts": [{"name": "深圳市", "adcode": "440300", "citycode": "0755", "center": "114.057868,22.543099", "level": "city", "districts": []}]}
        return {
            "status": "1",
            "districts": [
                {"name": "南山区", "adcode": "230404", "citycode": "0468", "center": "130.285991,47.315121", "level": "district", "polyline": hegang_polyline},
                {"name": "南山区", "adcode": "440305", "citycode": "0755", "center": "113.930478,22.533191", "level": "district", "polyline": shenzhen_polyline},
            ],
        }

    provider._get = fake_get
    district = provider.fetch_district("南山区", "深圳市", "DISTRICT")
    assert district.adcode == "440305"
    assert district.center_lat == pytest.approx(22.533191)
    geom = shape(district.geometry)
    assert geom.is_valid and geom.bounds == pytest.approx((113.90, 22.50, 113.96, 22.56))
    assert district.coordinateSystem == "GCJ02"


def test_amap_district_ambiguous_without_city_is_explicit_error():
    provider = _amap()

    def fake_get(path, params):
        if params["subdistrict"] == 1:
            return {"status": "1", "districts": []}
        shenzhen_polyline = "113.90,22.50;113.96,22.50;113.96,22.56;113.90,22.56;113.90,22.50"
        return {
            "status": "1",
            "districts": [
                {"name": "南山区", "adcode": "230404", "citycode": "0468", "center": "130.28,47.31", "level": "district", "polyline": shenzhen_polyline},
                {"name": "南山区", "adcode": "440305", "citycode": "0755", "center": "113.93,22.53", "level": "district", "polyline": shenzhen_polyline},
            ],
        }

    provider._get = fake_get
    with pytest.raises(AppError) as info:
        provider.fetch_district("南山区", None, "DISTRICT")
    assert info.value.code == "REGION_NOT_FOUND"
    assert info.value.status_code == 409
    assert "不唯一" in info.value.message


def _region_polygon():
    return Polygon([(113.92, 22.52), (113.95, 22.52), (113.95, 22.54), (113.92, 22.54), (113.92, 22.52)])


def test_mock_provider_is_deterministic_and_clearly_labelled():
    provider = MockDataProvider()
    region = _region_polygon()
    a = provider.fetch_pharmacies(region)
    b = provider.fetch_pharmacies(region)
    assert a.provider == "MOCK" and a.data_mode == "MOCK"
    assert a.quality_status == "DEGRADED"
    assert a.feature_count >= 5
    assert any("MOCK" in w for w in a.warnings)
    coords_a = [f["geometry"]["coordinates"] for f in a.geojson["features"]]
    coords_b = [f["geometry"]["coordinates"] for f in b.geojson["features"]]
    assert coords_a == coords_b
    for lng, lat in coords_a:
        assert region.covers(Point(lng, lat))
    anchors = provider.fetch_demand_anchors(region)
    assert anchors.provider == "MOCK" and anchors.feature_count >= 15
    env = provider.fetch_environment(region)
    assert env["roads"].feature_count > 0
    assert env["waterways"].feature_count > 0
    assert env["bridges"].feature_count > 0
    for ds in env.values():
        assert ds.provider == "MOCK" and ds.data_mode == "MOCK"
        assert any("MOCK" in w for w in ds.warnings)


def test_mock_environment_differs_for_different_regions():
    provider = MockDataProvider()
    other = Polygon([(114.00, 22.60), (114.03, 22.60), (114.03, 22.62), (114.00, 22.62), (114.00, 22.60)])
    a = provider.fetch_pharmacies(_region_polygon())
    b = provider.fetch_pharmacies(other)
    assert a.geojson["features"][0]["geometry"]["coordinates"] != b.geojson["features"][0]["geometry"]["coordinates"]


def test_osm_provider_requires_realtime_online_source():
    provider = OsmProvider(make_settings(osm_enabled=True, osm_online_fallback_enabled=False))
    with pytest.raises(AppError) as info:
        provider.fetch_bundle((113.9, 22.5, 113.95, 22.55))
    assert info.value.code == "DATA_PROVIDER_ERROR"


@pytest.mark.skipif(
    os.environ.get("RUN_OSM_INTEGRATION") != "1",
    reason="实时 Overpass 集成测试较慢，设置 RUN_OSM_INTEGRATION=1 后运行",
)
def test_osm_realtime_overpass_integration_small_bbox():
    from app.core.config import Settings

    settings = Settings()
    provider = OsmProvider(settings)
    bundle = provider.fetch_bundle((114.04998039, 35.29003063, 114.07195463, 35.30804536))
    assert bundle["roads"].feature_count > 0
    assert bundle["roads"].source_coordinate_system == "WGS84"
    assert bundle["roads"].license_metadata.get("name") == "ODbL 1.0"
    assert bundle["roads"].meta.get("retrievalMethod") in ("OSM_OVERPASS_LIVE", "OSM_API_MAP_FALLBACK")
    assert bundle["waterways"].geojson["type"] == "FeatureCollection"
    stats = provider.fetch_walking_network_stats((114.04998039, 35.29003063, 114.07195463, 35.30804536))
    assert stats.get("available") is False and stats.get("status") == "NOT_AVAILABLE"
