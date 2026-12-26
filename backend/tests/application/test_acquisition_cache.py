"""AnalysisToolbox 采集缓存（有界 TTL-LRU）单元测试。"""

from __future__ import annotations

from app.application.analysis_toolbox import _AcquisitionCache


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_cache_returns_value_within_ttl_and_expires_after_ttl():
    clock = _FakeClock()
    cache = _AcquisitionCache(ttl_seconds=10.0, max_entries=4, clock=clock)
    cache.put_if_absent(("r1", "REAL", "PHARMACY"), "v1")  # type: ignore[arg-type]
    clock.advance(9.5)
    assert cache.get(("r1", "REAL", "PHARMACY")) == "v1"  # type: ignore[arg-type]
    clock.advance(0.6)
    assert cache.get(("r1", "REAL", "PHARMACY")) is None  # type: ignore[arg-type]
    assert len(cache) == 0


def test_cache_evicts_least_recently_used_when_full():
    clock = _FakeClock()
    cache = _AcquisitionCache(ttl_seconds=60.0, max_entries=2, clock=clock)
    cache.put_if_absent(("a", "MOCK", "PHARMACY"), "va")  # type: ignore[arg-type]
    cache.put_if_absent(("b", "MOCK", "PHARMACY"), "vb")  # type: ignore[arg-type]
    # 访问 a 使其变为最近使用，b 成为最旧
    assert cache.get(("a", "MOCK", "PHARMACY")) == "va"  # type: ignore[arg-type]
    cache.put_if_absent(("c", "MOCK", "PHARMACY"), "vc")  # type: ignore[arg-type]
    assert len(cache) == 2
    assert cache.get(("b", "MOCK", "PHARMACY")) is None  # type: ignore[arg-type]
    assert cache.get(("a", "MOCK", "PHARMACY")) == "va"  # type: ignore[arg-type]
    assert cache.get(("c", "MOCK", "PHARMACY")) == "vc"  # type: ignore[arg-type]


def test_put_if_absent_keeps_first_written_value_unless_expired():
    clock = _FakeClock()
    cache = _AcquisitionCache(ttl_seconds=5.0, max_entries=2, clock=clock)
    assert cache.put_if_absent(("k", "REAL", "PHARMACY"), "first") == "first"  # type: ignore[arg-type]
    assert cache.put_if_absent(("k", "REAL", "PHARMACY"), "second") == "first"  # type: ignore[arg-type]
    clock.advance(6.0)
    assert cache.put_if_absent(("k", "REAL", "PHARMACY"), "third") == "third"  # type: ignore[arg-type]


def test_zero_ttl_disables_cache_entirely():
    cache = _AcquisitionCache(ttl_seconds=0.0, max_entries=2)
    assert cache.put_if_absent(("k", "MOCK", "PHARMACY"), "v") == "v"  # type: ignore[arg-type]
    assert cache.get(("k", "MOCK", "PHARMACY")) is None  # type: ignore[arg-type]
    assert len(cache) == 0
