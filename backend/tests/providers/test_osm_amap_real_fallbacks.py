"""阶段 17：真实数据兜底（AMap 粗粒度 geocode→POI 文本搜索；本地 PBF 外→OSM API 在线真实数据）。"""

from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.providers.amap.client import AmapProvider
from app.providers.osm.client import OsmProvider
from tests.conftest import make_settings


def test_amap_geocode_refines_coarse_province_to_specific_poi_without_losing_original_on_failure(monkeypatch):
    provider = AmapProvider(make_settings(amap_web_service_key="test-key"))
    calls: list[str] = []

    def fake_get(path: str, params: dict):
        calls.append(path)
        if path == "/geocode/geo":
            return {"geocodes": [{"location": "113.753094,34.767052", "formatted_address": "河南省", "adcode": "410000", "city": [], "district": [], "level": "省"}]}
        if path == "/place/text":
            assert params["keywords"] == "河南师范大学"
            return {
                "pois": [
                    {"name": "河南师范大学", "pname": "河南省", "cityname": "新乡市", "adname": "牧野区", "address": "建设东路46号", "location": "113.915524,35.327753", "adcode": "410711"},
                ]
            }
        raise AssertionError(path)

    monkeypatch.setattr(provider, "_get", fake_get)
    geo = provider.geocode("河南师范大学")
    assert geo.provider == "AMAP_POI_TEXT" and geo.city == "新乡市" and geo.district == "牧野区"
    assert geo.longitude == 113.915524 and geo.latitude == 35.327753
    assert "河南师范大学" in geo.formattedAddress and "新乡市" in geo.formattedAddress
    assert calls == ["/geocode/geo", "/place/text"]

    # 粗粒度但非具体地物（纯行政区“南山区”）不走 POI 文本搜索
    calls.clear()

    def fake_get_admin(path: str, params: dict):
        calls.append(path)
        return {"geocodes": [{"location": "113.93,22.53", "formatted_address": "广东省深圳市南山区", "adcode": "440305", "city": "深圳市", "district": "南山区", "level": "区县"}]}

    monkeypatch.setattr(provider, "_get", fake_get_admin)
    district = provider.geocode("南山区")
    assert district.provider == "AMAP" and district.level == "区县" and calls == ["/geocode/geo"]


def test_osm_online_fallback_parses_real_osm_xml_roads_waterways_bridges_and_caches(monkeypatch):
    xml = """<?xml version='1.0' encoding='UTF-8'?>
<osm version='0.6'>
  <node id='1' lat='35.300' lon='113.900'/>
  <node id='2' lat='35.301' lon='113.901'/>
  <node id='3' lat='35.302' lon='113.902'/>
  <node id='4' lat='35.300' lon='113.900'/>
  <way id='11'><nd ref='1'/><nd ref='2'/><tag k='highway' v='residential'/><tag k='name' v='测试路'/></way>
  <way id='12'><nd ref='1'/><nd ref='2'/><nd ref='3'/><tag k='natural' v='water'/><tag k='name' v='测试湖'/></way>
  <way id='13'><nd ref='1'/><nd ref='2'/><tag k='bridge' v='yes'/><tag k='highway' v='residential'/></way>
  <way id='14'><nd ref='2'/><nd ref='3'/><tag k='tunnel' v='yes'/><tag k='highway' v='primary'/></way>
  <way id='15'><nd ref='1'/><nd ref='3'/><tag k='waterway' v='stream'/><tag k='name' v='测试河'/></way>
</osm>"""
    requests_seen: list[dict] = []

    class _Resp:
        status_code = 200
        content = xml.encode("utf-8")

    import requests

    def fake_get(url: str, params=None, headers=None, timeout=None):
        requests_seen.append({"url": url, "params": params, "timeout": timeout, "ua": (headers or {}).get("User-Agent")})
        return _Resp()

    monkeypatch.setattr(requests, "get", fake_get)
    settings = make_settings(osm_pbf_path="nonexistent-test.pbf", osm_online_fallback_enabled=True, osm_online_timeout_seconds=12.0)
    provider = OsmProvider(settings)
    bbox = (113.89, 35.29, 113.92, 35.32)
    bundle = provider._fetch_online_bundle(bbox)  # noqa: SLF001
    # 与本地 pyrosm highway 过滤一致：带 highway 标签的桥/隧道也属于道路要素
    assert bundle["roads"].feature_count == 3
    assert any(f["properties"].get("name") == "测试路" for f in bundle["roads"].geojson["features"])
    road_feature = bundle["roads"].geojson["features"][0]
    assert road_feature["geometry"]["type"] == "LineString"
    assert bundle["waterways"].feature_count == 2  # 1 water area polygon + 1 waterway line
    kinds = {f["properties"]["kind"] for f in bundle["waterways"].geojson["features"]}
    assert kinds == {"water_area", "waterway"}
    assert bundle["bridges"].feature_count == 2
    assert {f["properties"]["kind"] for f in bundle["bridges"].geojson["features"]} == {"bridge", "tunnel"}
    for name in ("roads", "waterways", "bridges"):
        ds = bundle[name]
        assert ds.provider == "OSM" and ds.data_mode == "REAL"
        assert ds.license_metadata["attribution"] == "© OpenStreetMap contributors"
        assert ds.meta["retrievalMethod"] == "OSM_API_MAP_FALLBACK"
        assert "openstreetmap.org/api/0.6/map" in ds.raw_reference
    assert requests_seen[0]["url"] == "https://api.openstreetmap.org/api/0.6/map"
    assert requests_seen[0]["params"]["bbox"] == "113.89,35.29,113.92,35.32"
    assert "CityDomainBrain" in requests_seen[0]["ua"] and requests_seen[0]["timeout"] == 12.0
    # 同 bbox 第二次复用内存缓存，不重复请求公共 OSM API
    provider._fetch_online_bundle(bbox)  # noqa: SLF001
    assert len(requests_seen) == 1
    # bbox 过大时不请求在线 API，显式报 DATA_PROVIDER_ERROR
    with pytest.raises(AppError) as exc:
        provider._fetch_online_bundle((110.0, 30.0, 115.0, 35.0))  # noqa: SLF001
    assert exc.value.code == "DATA_PROVIDER_ERROR"


def test_osm_online_fallback_retries_transient_ssl_failure(monkeypatch):
    import requests

    xml = """<?xml version='1.0' encoding='UTF-8'?>
<osm version='0.6'>
  <node id='1' lat='35.300' lon='113.900'/>
  <node id='2' lat='35.301' lon='113.901'/>
  <way id='11'><nd ref='1'/><nd ref='2'/><tag k='highway' v='residential'/></way>
</osm>"""
    calls: list[int] = []

    class _Resp:
        status_code = 200
        content = xml.encode("utf-8")

    def flaky_get(url: str, params=None, headers=None, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING")
        return _Resp()

    monkeypatch.setattr(requests, "get", flaky_get)
    monkeypatch.setattr("app.providers.osm.client.time.sleep", lambda _: None)
    settings = make_settings(osm_pbf_path="nonexistent-test.pbf", osm_online_fallback_enabled=True, osm_online_max_attempts=3)
    provider = OsmProvider(settings)
    bundle = provider._fetch_online_bundle((113.89, 35.29, 113.92, 35.32))  # noqa: SLF001
    assert bundle["roads"].feature_count == 1
    assert len(calls) == 2


def test_overpass_realtime_fallback_parses_roads_waterways_bridges_and_caches(monkeypatch):
    import requests

    calls: list[dict] = []
    elements = [
        {"type": "way", "id": 11, "geometry": [{"lat": 35.300, "lon": 113.900}, {"lat": 35.301, "lon": 113.901}], "tags": {"highway": "residential", "name": "测试路"}},
        {
            "type": "way",
            "id": 12,
            "geometry": [{"lat": 35.300, "lon": 113.900}, {"lat": 35.300, "lon": 113.901}, {"lat": 35.301, "lon": 113.901}, {"lat": 35.300, "lon": 113.900}],
            "tags": {"natural": "water", "name": "测试湖"},
        },
        {"type": "way", "id": 13, "geometry": [{"lat": 35.300, "lon": 113.900}, {"lat": 35.301, "lon": 113.901}], "tags": {"bridge": "yes", "highway": "residential"}},
        {"type": "way", "id": 14, "geometry": [{"lat": 35.301, "lon": 113.900}, {"lat": 35.302, "lon": 113.902}], "tags": {"tunnel": "yes", "highway": "primary"}},
        {"type": "way", "id": 15, "geometry": [{"lat": 35.300, "lon": 113.900}, {"lat": 35.302, "lon": 113.902}], "tags": {"waterway": "stream", "name": "测试河"}},
    ]

    class _Resp:
        status_code = 200
        def json(self):
            return {"elements": elements}

    def fake_post(url: str, data=None, headers=None, timeout=None):
        calls.append({"url": url, "data": data, "headers": headers, "timeout": timeout})
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)
    settings = make_settings(osm_pbf_path="nonexistent-test.pbf", osm_online_fallback_enabled=True, osm_overpass_timeout_seconds=20.0)
    provider = OsmProvider(settings)
    bbox = (113.89, 35.29, 113.92, 35.32)
    bundle = provider._fetch_overpass_bundle(bbox)  # noqa: SLF001
    assert bundle["roads"].feature_count == 3
    road_feature = bundle["roads"].geojson["features"][0]
    assert road_feature["geometry"]["type"] == "LineString" and road_feature["properties"]["name"] == "测试路"
    assert bundle["waterways"].feature_count == 2
    assert {f["properties"]["kind"] for f in bundle["waterways"].geojson["features"]} == {"water_area", "waterway"}
    water_area = next(f for f in bundle["waterways"].geojson["features"] if f["properties"]["kind"] == "water_area")
    assert water_area["geometry"]["type"] == "Polygon"
    assert bundle["bridges"].feature_count == 2
    assert {f["properties"]["kind"] for f in bundle["bridges"].geojson["features"]} == {"bridge", "tunnel"}
    for name in ("roads", "waterways", "bridges"):
        ds = bundle[name]
        assert ds.provider == "OSM" and ds.data_mode == "REAL"
        assert ds.meta["retrievalMethod"] == "OSM_OVERPASS_LIVE"
        assert "Overpass API 实时查询" in ds.raw_reference
    assert len(calls) == 1 and calls[0]["url"] == settings.osm_overpass_api_url
    assert "way[\"highway\"]" in calls[0]["data"]["data"] and "out geom" in calls[0]["data"]["data"]
    assert "CityDomainBrain" in calls[0]["headers"]["User-Agent"] and calls[0]["timeout"] == 20.0
    # 同 bbox 第二次走内存缓存
    provider._fetch_overpass_bundle(bbox)  # noqa: SLF001
    assert len(calls) == 1
