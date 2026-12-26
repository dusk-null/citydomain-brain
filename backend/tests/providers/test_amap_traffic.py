"""高德交通态势（车行路况代理）接口与地图数据服务归一化测试。"""

from __future__ import annotations

import pytest

from app.application.map_data_service import MapDataService
from app.core.exceptions import AppError
from app.providers.amap.client import AmapProvider
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84, wgs84_to_gcj02
from tests.conftest import make_settings


def test_amap_traffic_snapshot_parses_roads_and_caches(monkeypatch):
    provider = AmapProvider(make_settings(amap_web_service_key="test-key", walking_realtime_traffic_cache_ttl_seconds=300.0))
    calls: list[tuple[str, dict]] = []

    def fake_get(path: str, params: dict):
        calls.append((path, params))
        return {
            "status": "1",
            "trafficinfo": {
                "description": "测试区域路况",
                "evaluation": {"status": "缓行", "expedite": "60", "congested": "40"},
                "roads": [
                    {
                        "name": "人民路",
                        "status": "3",
                        "direction": "南向北",
                        "speed": "12",
                        "polyline": "113.90,35.30;113.91,35.30",
                        "lcodes": "430102",
                    },
                    {"name": "无几何路", "status": "畅通", "polyline": ""},
                    {"name": "严重拥堵路", "status": "严重拥堵", "polyline": "113.90,35.31;113.905,35.31"},
                ],
            },
        }

    monkeypatch.setattr(provider, "_get", fake_get)
    bbox = (113.89, 35.29, 113.92, 35.32)
    snapshot = provider.fetch_traffic_snapshot(bbox)
    assert calls[0][0] == "/traffic/status/rectangle"
    assert calls[0][1]["rectangle"] == "113.890000,35.290000;113.920000,35.320000"
    assert snapshot["available"] is True and snapshot["coordinateSystem"] == "GCJ02"
    assert snapshot["roadCount"] == 3 and snapshot["segmentCount"] == 2
    statuses = {road["name"]: road["status"] for road in snapshot["roads"]}
    assert statuses == {"人民路": "CONGESTED", "严重拥堵路": "SEVERE_CONGESTION"}
    assert snapshot["roads"][0]["statusText"] == "拥堵" and snapshot["roads"][0]["speedKmh"] == 12.0
    assert snapshot["roads"][0]["polyline"][0] == [113.90, 35.30]
    assert "机动车" in snapshot["note"]

    # TTL 缓存命中：同一 bbox 不再请求
    assert provider.fetch_traffic_snapshot(bbox) == snapshot
    assert len(calls) == 1


def test_map_data_service_converts_traffic_to_wgs84_and_degrades():
    study_lng, study_lat = 113.91, 35.30
    gcj_lng, gcj_lat = wgs84_to_gcj02(study_lng, study_lat)
    back_lng, back_lat = gcj02_to_wgs84(gcj_lng, gcj_lat)
    assert back_lng == pytest.approx(study_lng, abs=1e-6) and back_lat == pytest.approx(study_lat, abs=1e-6)

    class FakeAmap:
        def fetch_traffic_snapshot(self, bbox_gcj02):
            min_lng, min_lat, max_lng, max_lat = bbox_gcj02
            assert min_lng < max_lng and min_lat < max_lat
            return {
                "provider": "AMAP",
                "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
                "available": True,
                "status": "AVAILABLE",
                "observedAt": "2026-12-25T10:00:00Z",
                "roadCount": 1,
                "segmentCount": 1,
                "warnings": [],
                "roads": [{"name": "测试路", "status": "CONGESTED", "polyline": [[gcj_lng, gcj_lat], [gcj_lng + 0.01, gcj_lat]]}],
            }

    service = MapDataService(make_settings(), FakeAmap(), osm=object(), mock=object())  # type: ignore[arg-type]
    snapshot = service.fetch_realtime_traffic((113.90, 35.29, 113.92, 35.31))
    assert snapshot["available"] is True and snapshot["coordinateSystem"] == "WGS84"
    lng, lat = snapshot["roads"][0]["polyline"][0]
    assert lng == pytest.approx(study_lng, abs=1e-5) and lat == pytest.approx(study_lat, abs=1e-5)

    class FailingAmap:
        def fetch_traffic_snapshot(self, bbox_gcj02):
            raise RuntimeError("amap quota exceeded")

    degraded = MapDataService(make_settings(), FailingAmap(), osm=object(), mock=object()).fetch_realtime_traffic((113.90, 35.29, 113.92, 35.31))  # type: ignore[arg-type]
    assert degraded["available"] is False and degraded["status"] == "UNAVAILABLE"
    assert any("高德交通态势获取失败" in w for w in degraded["warnings"])

    unsupported = MapDataService(make_settings(), object(), osm=object(), mock=object()).fetch_realtime_traffic((113.90, 35.29, 113.92, 35.31))  # type: ignore[arg-type]
    assert unsupported["available"] is False and any("不支持交通态势" in w for w in unsupported["warnings"])


def test_amap_traffic_out_of_coverage_returns_no_data_snapshot(monkeypatch):
    provider = AmapProvider(make_settings(amap_web_service_key="test-key"))

    def fake_get(path: str, params: dict):
        raise AppError(
            "DATA_PROVIDER_ERROR",
            "高德 API 返回错误：UNKNOWN_ERROR（infocode=20003）",
            {"provider": "AMAP", "path": path, "info": "UNKNOWN_ERROR", "infocode": "20003"},
            status_code=502,
        )

    monkeypatch.setattr(provider, "_get", fake_get)
    snapshot = provider.fetch_traffic_snapshot((114.05, 35.29, 114.07, 35.31))
    assert snapshot["available"] is False and snapshot["status"] == "NO_DATA"
    assert snapshot["segmentCount"] == 0
    assert any("无覆盖" in w and "20003" in w for w in snapshot["warnings"])
