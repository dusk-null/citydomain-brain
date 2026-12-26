"""DEM 高程提供方（步行坡度采样）单元测试：批量、缓存、降级、非法输入。"""

from __future__ import annotations

import json

import pytest

from app.providers.elevation.client import ElevationProvider, elevation_key
from tests.conftest import make_settings


def _settings(**overrides):
    base = {"walking_dem_cache_ttl_seconds": 3600.0, "walking_dem_cache_max_entries": 100}
    base.update(overrides)
    return make_settings(**base)


def test_elevation_provider_batches_caches_memory_and_disk(tmp_path):
    calls: list[dict] = []

    def fake_fetch(url: str, params: dict):
        calls.append(params)
        lats = [float(v) for v in params["latitude"].split(",")]
        return {"elevation": [100.0 + lat for lat in lats]}

    provider = ElevationProvider(_settings(), fetch_json=fake_fetch, cache_dir=tmp_path)
    points = [(113.90, 35.30), (113.91, 35.31), (113.90, 35.30), (113.95, 35.35)]
    values = provider.sample_many(points)
    assert len(calls) == 1
    assert len(values) == 4 and all(value is not None for value in values)
    assert values[0] == values[2] == pytest.approx(135.30, abs=1e-6)
    assert values[1] == pytest.approx(135.31, abs=1e-6)
    assert provider.stats["livePoints"] == 3 and provider.stats["requests"] == 1

    # 进程内缓存命中：不再请求
    assert provider.sample_many(points) == values
    assert len(calls) == 1

    # 新实例（模拟重启）命中磁盘缓存：fetch 不允许被调用
    def fail_fetch(url: str, params: dict):
        raise AssertionError("should hit disk cache")

    restored = ElevationProvider(_settings(), fetch_json=fail_fetch, cache_dir=tmp_path)
    assert restored.sample_many(points) == values
    cache_file = tmp_path / "elevation_cache.json"
    assert cache_file.exists() and "entries" in json.loads(cache_file.read_text(encoding="utf-8"))


def test_elevation_provider_splits_large_requests_into_batches(tmp_path):
    calls: list[int] = []

    def fake_fetch(url: str, params: dict):
        lats = params["latitude"].split(",")
        calls.append(len(lats))
        return {"elevation": [10.0] * len(lats)}

    provider = ElevationProvider(_settings(), fetch_json=fake_fetch, cache_dir=tmp_path)
    points = [(113.9 + i * 0.001, 35.3) for i in range(150)]
    values = provider.sample_many(points)
    assert len(values) == 150 and all(value == 10.0 for value in values)
    assert calls == [100, 50]


def test_elevation_failure_returns_none_and_uses_cooldown(tmp_path):
    calls = {"n": 0}

    def broken_fetch(url: str, params: dict):
        calls["n"] += 1
        raise RuntimeError("offline")

    provider = ElevationProvider(_settings(), fetch_json=broken_fetch, cache_dir=tmp_path, failure_cooldown_seconds=60.0)
    assert provider.sample_many([(113.90, 35.30), (113.91, 35.31)]) == [None, None]
    assert provider.stats["failedRequests"] == 1
    # 冷却期内不再请求，但仍返回 None
    assert provider.sample_many([(113.92, 35.32)]) == [None]
    assert calls["n"] == 1


def test_elevation_rejects_invalid_coordinates_and_mismatched_payload(tmp_path):
    def bad_payload(url: str, params: dict):
        return {"elevation": [12.0]}  # 长度不匹配

    provider = ElevationProvider(_settings(), fetch_json=bad_payload, cache_dir=tmp_path)
    assert provider.sample_many([(200.0, 35.3), (113.9, 95.0), (float("nan"), 35.3)]) == [None, None, None]
    assert provider.stats["requests"] == 0  # 全部非法，不发请求
    assert provider.sample_many([(113.9, 35.3), (113.91, 35.31)]) == [None, None]
    assert provider.stats["failedRequests"] == 1


def test_elevation_key_rounds_to_dem_resolution():
    assert elevation_key(113.90001, 35.30001) == elevation_key(113.90004, 35.30004)
    assert elevation_key(113.9, 35.3) != elevation_key(113.9002, 35.3)


def test_elevation_http_client_bypasses_env_proxy_by_default(monkeypatch, tmp_path):
    import app.providers.elevation.client as elevation_module

    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"elevation": [72.0]}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params):
            captured["url"] = url
            captured["params"] = params
            return FakeResponse()

    monkeypatch.setattr(elevation_module.httpx, "Client", FakeClient)
    provider = ElevationProvider(_settings(walking_dem_use_env_proxy=False), cache_dir=tmp_path)
    assert provider.sample_many([(114.061, 35.299)]) == [72.0]
    assert captured["trust_env"] is False

    provider_proxy = ElevationProvider(_settings(walking_dem_use_env_proxy=True), cache_dir=tmp_path / "proxy")
    assert provider_proxy.sample_many([(114.062, 35.299)]) == [72.0]
    assert captured["trust_env"] is True
