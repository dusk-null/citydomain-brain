"""OSM 磁盘缓存（跨实例/重启复用）单元测试。"""

from __future__ import annotations

import time

from app.domain.dataset import UnifiedDataset
from app.providers.osm.client import OsmProvider
from app.providers.osm.disk_cache import OsmDiskCache
from tests.conftest import make_settings

BBOX_A = (113.90, 22.50, 113.92, 22.52)
BBOX_B = (113.92, 22.50, 113.94, 22.52)
BBOX_C = (113.94, 22.50, 113.96, 22.52)


def _bundle(tag: str):
    return {
        "roads": UnifiedDataset(
            dataset_id=f"ds_osm_road_{tag}",
            dataset_type="ROAD",
            provider="OSM",
            data_mode="REAL",
            feature_count=1,
            geojson={
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[113.91, 22.51], [113.915, 22.515]]},
                        "properties": {"highway": "residential", "kind": "road"},
                    }
                ],
            },
            meta={"bbox": list(BBOX_A), "retrievalMethod": "OSM_OVERPASS_LIVE"},
        ),
        "waterways": UnifiedDataset(
            dataset_id=f"ds_osm_water_{tag}",
            dataset_type="WATERWAY",
            provider="OSM",
            data_mode="REAL",
            geojson={"type": "FeatureCollection", "features": []},
        ),
    }


def test_disk_cache_roundtrip_across_instances(tmp_path):
    cache_a = OsmDiskCache(tmp_path, ttl_seconds=60.0, max_entries=4)
    bundle = _bundle("a")
    cache_a.set(BBOX_A, bundle)
    assert cache_a.stats()["entries"] == 1

    # 新实例（模拟重启/另一进程）无需原对象内存即可读回
    cache_b = OsmDiskCache(tmp_path, ttl_seconds=60.0, max_entries=4)
    restored = cache_b.get(BBOX_A)
    assert restored is not None
    assert set(restored) == {"roads", "waterways"}
    assert restored["roads"].model_dump(mode="json") == bundle["roads"].model_dump(mode="json")
    assert restored["roads"].geojson == bundle["roads"].geojson
    assert restored["roads"].feature_count == 1


def test_disk_cache_ttl_expiry_and_corruption_recovery(tmp_path):
    cache = OsmDiskCache(tmp_path, ttl_seconds=0.05, max_entries=4)
    cache.set(BBOX_A, _bundle("ttl"))
    assert cache.get(BBOX_A) is not None
    time.sleep(0.08)
    assert cache.get(BBOX_A) is None
    assert cache.stats()["entries"] == 0  # 过期文件被清理

    cache_ok = OsmDiskCache(tmp_path, ttl_seconds=60.0, max_entries=4)
    cache_ok.set(BBOX_B, _bundle("bad"))
    bad_path = cache_ok._path(BBOX_B)  # noqa: SLF001
    bad_path.write_text("{not valid json", encoding="utf-8")
    assert cache_ok.get(BBOX_B) is None
    assert not bad_path.exists()


def test_disk_cache_bounded_entries_and_non_dataset_values_skipped(tmp_path):
    cache = OsmDiskCache(tmp_path, ttl_seconds=60.0, max_entries=2)
    for idx, bbox in enumerate((BBOX_A, BBOX_B, BBOX_C)):
        cache.set(bbox, _bundle(str(idx)))
        time.sleep(0.01)  # 让 mtime 足够区分先后
    assert cache.stats()["entries"] == 2
    assert cache.get(BBOX_A) is None
    assert cache.get(BBOX_B) is not None
    assert cache.get(BBOX_C) is not None

    cache.set(BBOX_A, {"roads": None})  # type: ignore[dict-item]
    assert cache.get(BBOX_A) is None
    assert cache.stats()["entries"] == 2


def test_provider_uses_disk_cache_after_restart(tmp_path):
    settings = make_settings(osm_disk_cache_enabled=True, osm_disk_cache_dir=str(tmp_path))
    first = OsmProvider(settings)
    assert first.disk_cache is not None
    first._cache_set(BBOX_A, _bundle("provider"))  # noqa: SLF001
    assert len(first._online_cache) == 1  # noqa: SLF001

    # 第二个 Provider 内存为空，应从磁盘命中并回填内存
    second = OsmProvider(settings)
    assert second._online_cache == {}  # noqa: SLF001
    restored = second._cache_get(BBOX_A)  # noqa: SLF001
    assert restored is not None and "roads" in restored
    assert len(second._online_cache) == 1  # noqa: SLF001

    # TTL 关闭时不读盘
    second.cache_ttl_seconds = 0.0
    assert second._cache_get(BBOX_A) is None  # noqa: SLF001


def test_provider_disk_cache_can_be_disabled(tmp_path):
    settings = make_settings(osm_disk_cache_enabled=False, osm_disk_cache_dir=str(tmp_path))
    provider = OsmProvider(settings)
    assert provider.disk_cache is None
    provider._cache_set(BBOX_A, _bundle("off"))  # noqa: SLF001
    assert list(tmp_path.glob("osm_*.json")) == []
    assert provider._cache_get(BBOX_A) is not None  # noqa: SLF001
