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
    settings = make_settings(osm_online_fallback_enabled=True, osm_online_timeout_seconds=12.0)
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
        assert ds.meta["provenance"]["dataSource"] == "OSM"
        assert ds.meta["provenance"]["retrievalMethod"] == "OSM_API_MAP_FALLBACK"
        assert ds.meta["provenance"]["retrievalStatus"] == "SUCCESS"
        assert ds.meta["provenance"]["fetchedAt"]
        assert "openstreetmap.org/api/0.6/map" in ds.raw_reference
    # XML 备用只手写解析 way、不解析 relation 水体：必须降级并触发高德近似兜底
    assert bundle["waterways"].quality_status == "DEGRADED"
    assert bundle["waterways"].meta["waterCompleteness"] == "PARTIAL"
    assert bundle["waterways"].meta["provenance"]["completeness"] == "PARTIAL"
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
    settings = make_settings(osm_online_fallback_enabled=True, osm_online_max_attempts=3)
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
    settings = make_settings(osm_online_fallback_enabled=True, osm_overpass_timeout_seconds=20.0)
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


def test_osm_realtime_unavailable_bundle_has_explicit_unavailable_provenance(monkeypatch):
    import requests

    def fail_get(*args, **kwargs):
        raise requests.exceptions.ConnectTimeout("simulated network timeout")

    monkeypatch.setattr(requests, "get", fail_get)
    settings = make_settings(
        osm_enabled=True,
        osm_online_fallback_enabled=True,
        osm_overpass_enabled=False,
        osm_online_max_attempts=1,
        osm_online_timeout_seconds=0.01,
    )
    provider = OsmProvider(settings)
    bundle = provider.fetch_bundle((113.89, 35.29, 113.93, 35.33))
    assert bundle["roads"].feature_count == 0
    for name in ("roads", "waterways", "bridges"):
        ds = bundle[name]
        assert ds.provider == "OSM" and ds.data_mode == "REAL"
        assert ds.meta["retrievalMethod"] == "OSM_LIVE_UNAVAILABLE"
        assert ds.meta["provenance"]["retrievalMethod"] == "OSM_LIVE_UNAVAILABLE"
        assert ds.meta["provenance"]["retrievalStatus"] == "UNAVAILABLE"
        assert ds.meta["provenance"]["completeness"] == "UNAVAILABLE"
        assert ds.meta["provenance"]["degradationReason"]
    assert bundle["waterways"].meta["waterCompleteness"] == "UNAVAILABLE"


# ---------------------------------------------------------------- P1-3 relation 水体
def _ring(center_lon: float, center_lat: float, delta: float = 0.004) -> list[dict[str, float]]:
    return [
        {"lon": center_lon - delta, "lat": center_lat - delta},
        {"lon": center_lon + delta, "lat": center_lat - delta},
        {"lon": center_lon + delta, "lat": center_lat + delta},
        {"lon": center_lon - delta, "lat": center_lat + delta},
        {"lon": center_lon - delta, "lat": center_lat - delta},
    ]


def _relation(center_lon: float = 113.91, center_lat: float = 35.31, *, inner: bool = False, missing: bool = False, invalid: bool = False) -> dict:
    members = [{"type": "way", "ref": 1, "role": "outer", "geometry": _ring(center_lon, center_lat)}]
    if inner:
        members.append({"type": "way", "ref": 2, "role": "inner", "geometry": _ring(center_lon, center_lat, 0.001)})
    if missing:
        members.append({"type": "way", "ref": 3, "role": "outer"})
    if invalid:
        members = [
            {
                "type": "way",
                "ref": 4,
                "role": "outer",
                "geometry": [
                    {"lon": center_lon - 0.002, "lat": center_lat - 0.002},
                    {"lon": center_lon + 0.002, "lat": center_lat + 0.002},
                    {"lon": center_lon + 0.002, "lat": center_lat - 0.002},
                    {"lon": center_lon - 0.002, "lat": center_lat + 0.002},
                    {"lon": center_lon - 0.002, "lat": center_lat - 0.002},
                ],
            }
        ]
    return {"type": "relation", "id": 900, "tags": {"natural": "water", "name": "测试湖"}, "members": members}


def _overpass_water_bundle(monkeypatch, elements: list[dict], *, remark: str | None = None):
    import requests

    class _Resp:
        status_code = 200

        def json(self):
            payload = {"elements": elements}
            if remark:
                payload["remark"] = remark
            return payload

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: _Resp())
    provider = OsmProvider(make_settings(osm_online_fallback_enabled=True, osm_overpass_timeout_seconds=20.0))
    return provider._fetch_overpass_bundle((113.89, 35.29, 113.93, 35.33))  # noqa: SLF001


def test_overpass_relation_only_lake_and_relation_plus_small_river_are_complete(monkeypatch):
    import json

    from shapely.geometry import shape

    from app.agent.graph.nodes import _needs_water_fallback

    relation_bundle = _overpass_water_bundle(monkeypatch, [_relation()])
    ds = relation_bundle["waterways"]
    assert ds.feature_count == 1 and ds.quality_status == "GOOD"
    feature = ds.geojson["features"][0]
    assert feature["geometry"]["type"] == "Polygon" and feature["properties"]["osmType"] == "relation"
    assert ds.meta["waterCompleteness"] == "COMPLETE"
    assert ds.meta["provenance"]["retrievalMethod"] == "OSM_OVERPASS_LIVE"
    assert ds.meta["provenance"]["dataSource"] == "OSM"
    lake_geom = shape(feature["geometry"])
    assert not _needs_water_fallback("REAL", lake_geom, ds.meta)

    river = {
        "type": "way",
        "id": 20,
        "tags": {"waterway": "stream", "name": "小河"},
        "geometry": [{"lat": 35.29, "lon": 113.89}, {"lat": 35.30, "lon": 113.90}],
    }
    both = _overpass_water_bundle(monkeypatch, [_relation(), river])
    ds2 = both["waterways"]
    assert ds2.feature_count == 2
    assert ds2.meta["waterCompleteness"] == "COMPLETE"
    assert {f["properties"]["kind"] for f in ds2.geojson["features"]} == {"water_area", "waterway"}
    # 存在一条河流并不能掩盖 relation 解析失败：PARTIAL/NO_WATER_DATA 必须触发兜底
    assert _needs_water_fallback("REAL", lake_geom, {"waterCompleteness": "PARTIAL"}) is True
    assert _needs_water_fallback("REAL", lake_geom, {"waterCompleteness": "NO_WATER_DATA"}) is True
    assert _needs_water_fallback("REAL", None, {"waterCompleteness": "COMPLETE"}) is True
    assert _needs_water_fallback("MOCK", lake_geom, {"waterCompleteness": "PARTIAL"}) is False
    assert json.dumps(ds.meta, ensure_ascii=False, default=str)


def test_overpass_relation_with_inner_ring_and_multiple_outer_members(monkeypatch):
    multi = _relation(inner=True)
    multi["members"].append({"type": "way", "ref": 5, "role": "outer", "geometry": _ring(113.925, 35.315, 0.002)})
    ds = _overpass_water_bundle(monkeypatch, [multi])["waterways"]
    assert ds.feature_count == 1 and ds.quality_status == "GOOD"
    geom = ds.geojson["features"][0]["geometry"]
    assert geom["type"] == "MultiPolygon"
    assert any(len(part) > 0 for part in [p[1:] for p in geom["coordinates"]])  # 含 hole ring


def test_overpass_missing_member_and_invalid_ring_mark_partial_without_silent_success(monkeypatch):
    partial = _overpass_water_bundle(monkeypatch, [_relation(missing=True)])["waterways"]
    assert partial.meta["waterCompleteness"] == "PARTIAL"
    assert partial.quality_status == "DEGRADED"
    issues = partial.meta["waterIssues"]
    assert any("missing_geometry_outer" in issue for issue in issues)
    assert any("不完整" in warning and "近似" in warning for warning in partial.warnings)

    invalid = _overpass_water_bundle(monkeypatch, [_relation(invalid=True)])["waterways"]
    assert invalid.meta["waterCompleteness"] == "PARTIAL"
    if invalid.feature_count:
        # 修复后的几何必须有效；不能把自相交多边形直接当精确湖泊
        from shapely.geometry import shape

        assert shape(invalid.geojson["features"][0]["geometry"]).is_valid
        assert any("invalid" in issue or "repaired" in issue for issue in invalid.meta["waterIssues"])
    else:
        assert any("outer_ring_invalid" in issue for issue in invalid.meta["waterIssues"])

    # Overpass remark 表示响应可能不完整：即使有一条 way 水系也必须降级并触发兜底
    way = {
        "type": "way", "id": 21, "tags": {"waterway": "stream"},
        "geometry": [{"lat": 35.29, "lon": 113.89}, {"lat": 35.30, "lon": 113.90}],
    }
    remark_bundle = _overpass_water_bundle(monkeypatch, [way], remark="runtime error: Query timed out")["waterways"]
    assert remark_bundle.feature_count == 1 and remark_bundle.meta["waterCompleteness"] == "PARTIAL"
    assert remark_bundle.quality_status == "DEGRADED"
    assert any("overpass_remark" in issue for issue in remark_bundle.meta["waterIssues"])


def test_overpass_relation_and_equivalent_way_are_deduplicated(monkeypatch):
    relation = _relation()
    same_way = {"type": "way", "id": 30, "tags": {"natural": "water", "name": "测试湖"}, "geometry": _ring(113.91, 35.31)}
    ds = _overpass_water_bundle(monkeypatch, [relation, same_way])["waterways"]
    assert ds.feature_count == 1
    assert ds.meta["waterDedupedCount"] == 1
    assert ds.meta["waterCompleteness"] == "COMPLETE"


def test_relation_lake_candidates_never_fall_inside_water_including_with_a_stream(monkeypatch):
    from shapely.geometry import Point, box, shape

    from app.spatial.candidates.generator import generate_candidates
    from app.spatial.coordinate.projection import project_to_metric

    relation = _relation(113.91, 35.31)
    river = {
        "type": "way", "id": 20, "tags": {"waterway": "stream"},
        "geometry": [{"lat": 35.29, "lon": 113.89}, {"lat": 35.30, "lon": 113.90}],
    }
    bundle = _overpass_water_bundle(monkeypatch, [relation, river])
    region_wgs = box(113.90, 35.30, 113.92, 35.32)
    region_metric, epsg = project_to_metric(region_wgs)
    water_features = bundle["waterways"].geojson["features"]
    lake = project_to_metric(shape(water_features[0]["geometry"]), epsg)[0]
    water_metric = project_to_metric(shape(water_features[1]["geometry"]), epsg)[0].union(lake)
    result = generate_candidates(
        uncovered_metric=region_metric,
        epsg=epsg,
        existing_lnglat=[],
        demand_points=[],
        threshold_meters=800.0,
        grid_spacing_meters=120.0,
        max_candidates=24,
        min_distance_to_existing_meters=0.0,
        water_exclusion_buffer_meters=30.0,
        water_metric=water_metric,
        roads_metric=None,
        scoring_weights={"demandDensity": 0.4, "coverageGap": 0.35, "roadAccessibility": 0.25},
        scoring_version="test",
        road_score_decay_meters=300.0,
        facility_label="药店",
        limitations_common=[],
    )
    assert result.candidates
    assert all(not lake.buffer(30.0).covers(Point(c.x, c.y)) for c in result.candidates)
    assert any(lake.buffer(300.0).covers(Point(c.x, c.y)) for c in result.candidates)  # 湖边仍有候选，不是把所有点删光


def test_overpass_bundle_includes_crossing_nodes_for_walking_impedance(monkeypatch):
    import requests

    elements = [
        {"type": "way", "id": 21, "geometry": [{"lat": 35.300, "lon": 113.900}, {"lat": 35.300, "lon": 113.902}], "tags": {"highway": "residential"}},
        {"type": "node", "id": 31, "lat": 35.300, "lon": 113.901, "tags": {"highway": "crossing", "crossing": "traffic_signals", "tactile_paving": "yes"}},
        {"type": "node", "id": 32, "lat": 35.300, "lon": 113.9015, "tags": {"highway": "crossing", "crossing": "zebra"}},
        {"type": "node", "id": 33, "lat": 35.300, "lon": 113.9005, "tags": {"highway": "street_lamp"}},
    ]

    class _Resp:
        status_code = 200

        def json(self):
            return {"elements": elements}

    captured: list[str] = []

    def fake_post(url: str, data=None, headers=None, timeout=None):
        captured.append(data["data"])
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)
    provider = OsmProvider(make_settings())
    bundle = provider._fetch_overpass_bundle((113.89, 35.29, 113.92, 35.32))  # noqa: SLF001
    crossings = bundle["crossings"]
    assert crossings.dataset_type == "WALKING_CROSSING" and crossings.feature_count == 2
    features = crossings.geojson["features"]
    assert {f["properties"]["crossing"] for f in features} == {"traffic_signals", "zebra"}
    signal = next(f for f in features if f["properties"]["crossing"] == "traffic_signals")
    assert signal["geometry"] == {"type": "Point", "coordinates": [113.901, 35.300]}
    assert signal["properties"]["tactile_paving"] == "yes" and signal["properties"]["kind"] == "walking_crossing"
    assert "node[\"highway\"=\"crossing\"]" in captured[0]
