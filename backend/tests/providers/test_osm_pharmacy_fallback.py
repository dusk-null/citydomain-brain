"""OSM Overpass 药店铺备用源测试（不访问真实网络）。"""

from __future__ import annotations

import pytest

from app.core.exceptions import AppError
from app.providers.osm.client import OsmProvider
from tests.conftest import make_settings


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


def _provider(monkeypatch, *, post):
    provider = OsmProvider(make_settings(osm_overpass_max_attempts=1, osm_overpass_timeout_seconds=5.0))
    import requests

    monkeypatch.setattr(requests, "post", post)
    return provider


def test_fetch_pharmacies_parses_nodes_and_centers(monkeypatch):
    captured: dict = {}

    def fake_post(url, data=None, timeout=None, headers=None):
        captured.update({"url": url, "data": data, "timeout": timeout, "headers": headers})
        return _FakeResponse(
            {
                "elements": [
                    {"type": "node", "id": 1, "lat": 35.301, "lon": 114.061, "tags": {"name": "康民大药房", "addr:street": "人民路", "addr:housenumber": "12"}},
                    {"type": "way", "id": 2, "center": {"lat": 35.302, "lon": 114.062}, "tags": {"name": "便民药房", "addr:city": "新乡市"}},
                    {"type": "node", "id": 3, "lat": None, "lon": None, "tags": {"name": "无坐标"}},
                    {"type": "way", "id": 4, "center": {"lat": 35.302, "lon": 114.062}, "tags": {"name": "重复点"}},
                ]
            }
        )

    provider = _provider(monkeypatch, post=fake_post)
    ds = provider.fetch_pharmacies((114.05, 35.29, 114.07, 35.31))
    assert captured["data"]["data"].count('amenity"') == 1 and "out center" in captured["data"]["data"]
    assert ds.dataset_type == "PHARMACY_POI" and ds.feature_count == 2
    assert ds.provider == "OSM" and ds.quality_status == "GOOD"
    assert ds.meta["retrievalMethod"] == "OSM_OVERPASS_PHARMACY"
    names = [f["properties"]["name"] for f in ds.geojson["features"]]
    assert names == ["康民大药房", "便民药房"]
    first = ds.geojson["features"][0]["properties"]
    assert first["address"] == "人民路 12" and first["osmId"] == 1 and first["osmType"] == "node"
    second = ds.geojson["features"][1]["properties"]
    assert second["address"] == "新乡市" and second["osmType"] == "way"


def test_fetch_pharmacies_empty_and_failure_are_explicit(monkeypatch):
    provider = _provider(monkeypatch, post=lambda *a, **k: _FakeResponse({"elements": []}))
    empty = provider.fetch_pharmacies((114.05, 35.29, 114.07, 35.31))
    assert empty.feature_count == 0 and empty.quality_status == "INSUFFICIENT"
    assert any("未返回区域内药店" in w for w in empty.warnings)
    assert empty.meta["provenance"]["retrievalStatus"] == "EMPTY"

    def broken_post(*args, **kwargs):
        raise RuntimeError("network down")

    provider2 = _provider(monkeypatch, post=broken_post)
    with pytest.raises(AppError) as excinfo:
        provider2.fetch_pharmacies((114.05, 35.29, 114.07, 35.31))
    assert excinfo.value.code == "DATA_PROVIDER_ERROR" and "RuntimeError" in excinfo.value.message

    with pytest.raises(AppError) as bbox_exc:
        provider.fetch_pharmacies((114.07, 35.29, 114.05, 35.31))
    assert bbox_exc.value.code == "DATA_PROVIDER_ERROR"
