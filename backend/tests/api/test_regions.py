"""区域接口测试：绘制/矩形/坐标体系/非法几何 + fake Provider 的地址缓冲与行政区。"""

from __future__ import annotations

import math

import pytest

from app.core.exceptions import AppError
from app.providers.amap.client import DistrictResult, GeocodeResult
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84
from tests.conftest import REGION_GEOMETRY_WGS84, draw_region


def _wrap_geom(coords):
    return {"type": "Polygon", "coordinates": [[*coords, coords[0]]]}


def test_drawing_wgs84_returns_standard_region(client):
    r = client.post("/api/v1/regions/drawing", json={"geometry": REGION_GEOMETRY_WGS84, "coordinateSystem": "WGS84"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] and body["requestId"]
    data = body["data"]
    assert data["regionId"].startswith("region_")
    assert data["regionType"] == "USER_DRAWING"
    assert data["geometryType"] == "Polygon"
    assert data["coordinateSystem"] == "WGS84"
    assert data["sourceCoordinateSystem"] == "WGS84"
    assert data["geometry"]["type"] == "Polygon"
    assert data["areaSquareMeters"] > 1_000_000
    assert data["metricCrs"].startswith("EPSG:")
    assert data["centroid"][0] == pytest.approx(113.935, abs=0.001)
    assert data["transformationApplied"]
    assert any("WGS84" in t for t in data["transformationApplied"])


def test_drawing_rectangle_is_converted_to_polygon(client):
    r = client.post(
        "/api/v1/regions/drawing",
        json={"geometry": {"type": "Rectangle", "coordinates": [113.92, 22.52, 113.95, 22.54]}, "coordinateSystem": "WGS84"},
    )
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["geometryType"] == "Polygon"
    assert data["geometry"]["type"] == "Polygon"
    assert any("Rectangle -> Polygon" in item for item in data["repairOperations"])


def test_drawing_gcj02_is_converted_to_internal_wgs84(client):
    gcj_coords = [[113.925, 22.525], [113.955, 22.525], [113.955, 22.545], [113.925, 22.545]]
    r = client.post("/api/v1/regions/drawing", json={"geometry": _wrap_geom(gcj_coords), "coordinateSystem": "GCJ02"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["sourceCoordinateSystem"] == "GCJ02"
    assert data["coordinateSystem"] == "WGS84"
    assert any("GCJ02->WGS84" in item for item in data["transformationApplied"])
    out_coords = data["geometry"]["coordinates"][0]
    # 输出坐标已纠偏：与输入 GCJ 坐标明显不同，且接近 gcj02_to_wgs84 的结果
    assert out_coords[0][0] != pytest.approx(gcj_coords[0][0], abs=1e-6)
    expected = gcj02_to_wgs84(gcj_coords[0][0], gcj_coords[0][1])
    assert out_coords[0][0] == pytest.approx(expected[0], abs=1e-6)
    assert out_coords[0][1] == pytest.approx(expected[1], abs=1e-6)
    assert data["areaSquareMeters"] > 1_000_000


def test_drawing_invalid_geometry_returns_invalid_geometry_code(client):
    r = client.post(
        "/api/v1/regions/drawing",
        json={"geometry": {"type": "Point", "coordinates": [113.9, 22.5]}, "coordinateSystem": "WGS84"},
    )
    assert r.status_code == 400
    body = r.json()
    assert body["success"] is False
    assert body["code"] == "INVALID_GEOMETRY"
    assert body["requestId"]


def test_drawing_unsupported_coordinate_system(client):
    r = client.post(
        "/api/v1/regions/drawing",
        json={"geometry": REGION_GEOMETRY_WGS84, "coordinateSystem": "EPSG_3857"},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "UNSUPPORTED_COORDINATE_SYSTEM"


def test_drawing_self_intersection_records_repairs(client):
    bowtie = _wrap_geom([[113.92, 22.52], [113.95, 22.54], [113.95, 22.52], [113.92, 22.54]])
    r = client.post("/api/v1/regions/drawing", json={"geometry": bowtie, "coordinateSystem": "WGS84"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["geometryType"] in ("Polygon", "MultiPolygon")
    assert any("make_valid" in item for item in data["repairOperations"])
    assert data["warnings"]


def test_geocode_missing_key_is_explicit_provider_error(client):
    container = client.app.state.container
    with pytest.raises(AppError) as excinfo:
        container.region_service.geocode("深圳大学", "深圳市")
    assert excinfo.value.code == "DATA_PROVIDER_ERROR" and excinfo.value.status_code == 503


def test_geocode_and_address_buffer_with_fake_provider(client):
    container = client.app.state.container

    def fake_geocode(address, city=None):
        return GeocodeResult(
            longitude=113.930478,
            latitude=22.533191,
            coordinateSystem="GCJ02",
            formattedAddress="广东省深圳市南山区深圳大学",
            provider="AMAP",
            adcode="440305",
            city="深圳市",
            district="南山区",
            level="兴趣点",
        )

    container.amap.geocode = fake_geocode
    service = container.region_service
    gd = service.geocode("深圳大学", "深圳市")
    assert gd["coordinateSystem"] == "GCJ02"
    assert gd["provider"] == "AMAP"
    assert gd["longitude"] == pytest.approx(113.930478)

    data = service.create_address_buffer("深圳大学", "深圳市", 1000).api_dump()
    assert data["regionType"] == "ADDRESS_BUFFER"
    assert data["geometryType"] == "Polygon"
    assert data["sourceCoordinateSystem"] == "GCJ02"
    assert data["coordinateSystem"] == "WGS84"
    assert data["radiusMeters"] == 1000.0
    assert data["areaSquareMeters"] == pytest.approx(math.pi * 1000**2, rel=0.01)
    wgs = gcj02_to_wgs84(113.930478, 22.533191)
    assert data["centroid"][0] == pytest.approx(wgs[0], abs=1e-6)
    assert data["centroid"][1] == pytest.approx(wgs[1], abs=1e-6)
    joined = " ".join(data["transformationApplied"])
    assert "GCJ02->WGS84" in joined and "buffer" in joined
    # 在米制 CRS 中 buffer，而不是经纬度上直接 buffer(1000)
    xs = [pt[0] for pt in data["geometry"]["coordinates"][0]]
    assert 0.017 < max(xs) - min(xs) < 0.02


def test_resize_address_buffer_refreshes_radius_in_region_name(client):
    """改分析范围半径后区域标题必须同步（不能出现“3000 米”标题 + 1000 米半径）。"""
    container = client.app.state.container

    def fake_geocode(address, city=None):
        return GeocodeResult(
            longitude=113.930478,
            latitude=22.533191,
            coordinateSystem="GCJ02",
            formattedAddress="广东省深圳市南山区深圳大学",
            provider="AMAP",
            adcode="440305",
            city="深圳市",
            district="南山区",
            level="兴趣点",
        )

    container.amap.geocode = fake_geocode
    service = container.region_service
    old = service.create_address_buffer("深圳大学", "深圳市", 3000)
    assert old.name == "深圳大学附近 3000 米"
    resized = service.resize_buffer_region(old.regionId, 1000)
    assert resized.regionId != old.regionId
    assert resized.radiusMeters == 1000.0
    assert resized.name == "深圳大学附近 1000 米"
    assert resized.formattedAddress == old.formattedAddress
    assert resized.areaSquareMeters == pytest.approx(math.pi * 1000**2, rel=0.01)
    # 原区域保持不可变（旧确认凭据仍绑定它）
    assert service.get_region(old.regionId).name == "深圳大学附近 3000 米"
    assert service.get_region(old.regionId).radiusMeters == 3000.0


def test_administrative_boundary_with_fake_provider(client):
    container = client.app.state.container

    def fake_fetch_district(name, city=None, level="DISTRICT"):
        return DistrictResult(
            name="南山区",
            adcode="440305",
            center_lng=113.930478,
            center_lat=22.533191,
            geometry={
                "type": "Polygon",
                "coordinates": [[[113.925, 22.525], [113.955, 22.525], [113.955, 22.545], [113.925, 22.545], [113.925, 22.525]]],
            },
            geometry_type="Polygon",
            level="district",
        )

    container.amap.fetch_district = fake_fetch_district
    data = container.region_service.create_administrative("南山区", "深圳市", "DISTRICT").api_dump()
    assert data["regionType"] == "ADMINISTRATIVE"
    assert data["name"] == "南山区"
    assert data["adcode"] == "440305"
    assert data["source"] == "AMAP"
    assert data["sourceCoordinateSystem"] == "GCJ02"
    assert data["coordinateSystem"] == "WGS84"
    assert data["geometryType"] in ("Polygon", "MultiPolygon")
    assert any("GCJ02->WGS84" in item for item in data["transformationApplied"])
    # GCJ→WGS 专用纠偏后坐标会平移（深圳一带经度减小、纬度增大），且不能与原始 GCJ 坐标混用
    xs = [pt[0] for pt in data["geometry"]["coordinates"][0]]
    ys = [pt[1] for pt in data["geometry"]["coordinates"][0]]
    assert min(xs) < 113.925 and max(ys) > 22.545
    assert data["areaSquareMeters"] > 5_000_000


def test_removed_precise_settings_region_http_routes_are_gone(client):
    for path, payload in (
        ("/api/v1/regions/geocode", {"address": "深圳大学", "city": "深圳市"}),
        ("/api/v1/regions/administrative", {"name": "南山区", "city": "深圳市", "level": "DISTRICT"}),
        ("/api/v1/regions/address-buffer", {"address": "深圳大学", "city": "深圳市", "radiusMeters": 1000}),
    ):
        assert client.post(path, json=payload).status_code == 404


def test_region_persisted_and_can_be_referenced_by_analysis(client):
    rid = draw_region(client)
    r = client.post(
        "/api/v1/analyses",
        json={"region": {"regionId": rid}, "userPrompt": "分析覆盖情况", "dataMode": "MOCK"},
    )
    assert r.status_code == 202
    assert r.json()["data"]["taskId"]


def test_analysis_with_unknown_region_returns_region_not_found(client):
    r = client.post("/api/v1/analyses", json={"region": {"regionId": "region_missing"}, "userPrompt": "分析覆盖"})
    assert r.status_code == 404
    assert r.json()["code"] == "REGION_NOT_FOUND"
