"""高程（DEM）提供方：为步行坡度采样提供批量高程查询。

- 默认使用 Open-Meteo Elevation API（Copernicus DEM GLO-90，免 Key，公网 HTTPS）；
- 坐标按 4 位小数（约 11 m，匹配 DEM 分辨率）取整后缓存：进程内有界 LRU + 落盘 JSON（TTL/条目上限）；
- 批量查询（单次最多 100 点）；任何网络/解析失败只对缺失点返回 None 并记录日志，
  由上层显式降级为 OSM incline 标签/平地处理并披露，绝不伪造高程。
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from app.core.config import BACKEND_DIR, Settings

logger = logging.getLogger(__name__)

DEFAULT_ELEVATION_API_URL = "https://api.open-meteo.com/v1/elevation"
DEFAULT_ELEVATION_CACHE_DIR = BACKEND_DIR / "data" / "cache" / "elevation"
ELEVATION_BATCH_SIZE = 100
_ELEVATION_KEY_DECIMALS = 4
_FAILURE_COOLDOWN_SECONDS = 60.0
_MEMORY_CACHE_MAX_ENTRIES = 4096


def elevation_key(lng: float, lat: float) -> str:
    """按 DEM 分辨率取整的缓存键（纬度在前，便于阅读）。"""
    return f"{float(lat):.{_ELEVATION_KEY_DECIMALS}f},{float(lng):.{_ELEVATION_KEY_DECIMALS}f}"


class ElevationDiskCache:
    """单个 JSON 文件保存坐标→高程（原子写，损坏/过期条目自动清理，绝不影响主流程）。"""

    def __init__(self, directory: str | Path, *, ttl_seconds: float, max_entries: int) -> None:
        self.directory = Path(directory)
        self.path = self.directory / "elevation_cache.json"
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, float]] | None = None

    def _load_locked(self) -> dict[str, dict[str, float]]:
        if self._entries is not None:
            return self._entries
        self._entries = {}
        if self.ttl_seconds <= 0:
            return self._entries
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if not isinstance(entries, dict):
                return self._entries
            now = time.time()
            for key, item in entries.items():
                if not isinstance(item, dict):
                    continue
                try:
                    elevation = float(item["elevation"])
                    stored_at = float(item["storedAt"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not math.isfinite(elevation) or now - stored_at > self.ttl_seconds:
                    continue
                self._entries[str(key)] = {"elevation": elevation, "storedAt": stored_at}
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 - 损坏文件视为未命中，不阻断
            logger.warning("DEM 高程磁盘缓存损坏，已忽略：%s", exc)
            self._entries = {}
        return self._entries

    def get_many(self, keys: list[str]) -> dict[str, float]:
        if not keys or self.ttl_seconds <= 0:
            return {}
        with self._lock:
            entries = self._load_locked()
            now = time.time()
            result: dict[str, float] = {}
            for key in keys:
                item = entries.get(key)
                if item is None:
                    continue
                if now - float(item["storedAt"]) > self.ttl_seconds:
                    entries.pop(key, None)
                    continue
                result[key] = float(item["elevation"])
            return result

    def set_many(self, values: dict[str, float]) -> None:
        if not values or self.ttl_seconds <= 0:
            return
        clean = {str(k): float(v) for k, v in values.items() if v is not None and math.isfinite(float(v))}
        if not clean:
            return
        with self._lock:
            entries = self._load_locked()
            now = time.time()
            for key, value in clean.items():
                entries[key] = {"elevation": value, "storedAt": now}
            if len(entries) > self.max_entries:
                ordered = sorted(entries.items(), key=lambda item: float(item[1]["storedAt"]))
                entries = dict(ordered[-self.max_entries :])
            self._entries = entries
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps({"entries": entries}, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            except Exception as exc:  # noqa: BLE001 - 落盘失败只降级为不缓存
                logger.warning("DEM 高程磁盘缓存写入失败，已跳过：%s", exc)

    def stats(self) -> dict[str, int]:
        with self._lock:
            entries = self._load_locked()
        return {"entries": len(entries)}


class ElevationProvider:
    """批量高程查询门面：sample_many(points_wgs84) -> list[float | None]。"""

    name = "ELEVATION"

    def __init__(
        self,
        settings: Settings,
        *,
        fetch_json: Callable[[str, dict[str, Any]], Any] | None = None,
        cache_dir: str | Path | None = None,
        failure_cooldown_seconds: float = _FAILURE_COOLDOWN_SECONDS,
    ) -> None:
        self.api_url = (settings.walking_dem_api_url or DEFAULT_ELEVATION_API_URL).strip()
        self.timeout = max(0.5, float(settings.walking_dem_timeout_seconds))
        self.use_env_proxy = bool(getattr(settings, "walking_dem_use_env_proxy", False))
        self.ttl_seconds = float(settings.walking_dem_cache_ttl_seconds)
        self.failure_cooldown_seconds = max(0.0, float(failure_cooldown_seconds))
        directory = cache_dir or settings.walking_dem_cache_dir or DEFAULT_ELEVATION_CACHE_DIR
        self.disk_cache = ElevationDiskCache(
            directory,
            ttl_seconds=self.ttl_seconds,
            max_entries=int(settings.walking_dem_cache_max_entries),
        )
        self._fetch_json = fetch_json or self._http_get_json
        self._lock = threading.Lock()
        self._memory: OrderedDict[str, tuple[float, float]] = OrderedDict()  # key -> (elevation, stored_at)
        self._failure_until = 0.0
        self.stats: dict[str, int] = {"requests": 0, "pointsRequested": 0, "cacheHits": 0, "livePoints": 0, "failedRequests": 0}

    def _http_get_json(self, url: str, params: dict[str, Any]) -> Any:
        # trust_env 由配置控制：默认直连公共高程 API，避免本机/环境代理导致 TLS 握手超时
        with httpx.Client(timeout=self.timeout, trust_env=self.use_env_proxy) as client:
            response = client.get(url, params=params)
            response.raise_for_status()
            return response.json()

    def _memory_get(self, key: str, now: float) -> float | None:
        item = self._memory.get(key)
        if item is None:
            return None
        elevation, stored_at = item
        if self.ttl_seconds <= 0 or now - stored_at > self.ttl_seconds:
            self._memory.pop(key, None)
            return None
        self._memory.move_to_end(key)
        return elevation

    def _memory_set(self, key: str, elevation: float, now: float) -> None:
        self._memory[key] = (elevation, now)
        self._memory.move_to_end(key)
        while len(self._memory) > _MEMORY_CACHE_MAX_ENTRIES:
            self._memory.popitem(last=False)

    def sample_many(self, points_wgs84: list[tuple[float, float]]) -> list[float | None]:
        """批量取高程；非法坐标/缓存缺失/服务失败对应位置返回 None（不抛异常）。"""
        if not points_wgs84:
            return []
        keys: list[str | None] = []
        coords: list[tuple[float, float] | None] = []
        for point in points_wgs84:
            try:
                lng, lat = float(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError):
                keys.append(None)
                coords.append(None)
                continue
            if not (math.isfinite(lng) and math.isfinite(lat)) or not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
                keys.append(None)
                coords.append(None)
                continue
            keys.append(elevation_key(lng, lat))
            coords.append((lng, lat))

        unique_keys = [k for k in dict.fromkeys(keys) if k is not None]
        found: dict[str, float] = {}
        if unique_keys:
            now = time.time()
            missing: list[str] = []
            representative: dict[str, tuple[float, float]] = {}
            for key, coord in zip(keys, coords, strict=False):
                if key is None or coord is None:
                    continue
                representative.setdefault(key, coord)
            with self._lock:
                for key in unique_keys:
                    value = self._memory_get(key, now)
                    if value is not None:
                        found[key] = value
                        self.stats["cacheHits"] += 1
                    else:
                        missing.append(key)
            if missing:
                disk_hits = self.disk_cache.get_many(missing)
                for key, value in disk_hits.items():
                    found[key] = value
                    self.stats["cacheHits"] += 1
                    with self._lock:
                        self._memory_set(key, value, now)
                missing = [k for k in missing if k not in found]
            if missing:
                self._fetch_missing(missing, representative, found)

        result: list[float | None] = []
        for key in keys:
            result.append(found.get(key) if key is not None else None)
        return result

    def _fetch_missing(self, missing: list[str], representative: dict[str, tuple[float, float]], found: dict[str, float]) -> None:
        if self.failure_cooldown_seconds > 0 and time.monotonic() < self._failure_until:
            return
        for start in range(0, len(missing), ELEVATION_BATCH_SIZE):
            batch = missing[start : start + ELEVATION_BATCH_SIZE]
            lats: list[str] = []
            lons: list[str] = []
            for key in batch:
                lng, lat = representative[key]
                lats.append(f"{lat:.{_ELEVATION_KEY_DECIMALS}f}")
                lons.append(f"{lng:.{_ELEVATION_KEY_DECIMALS}f}")
            params = {"latitude": ",".join(lats), "longitude": ",".join(lons)}
            try:
                self.stats["requests"] += 1
                payload = self._fetch_json(self.api_url, params)
                raw = payload.get("elevation") if isinstance(payload, dict) else payload
                if not isinstance(raw, (list, tuple)) or len(raw) != len(batch):
                    raise ValueError(f"高程响应点数不匹配：期望 {len(batch)}，实际 {type(raw).__name__}")
                batch_values: dict[str, float] = {}
                for key, value in zip(batch, raw, strict=False):
                    try:
                        elevation = float(value)
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(elevation) or not (-500.0 <= elevation <= 9000.0):
                        continue
                    batch_values[key] = elevation
                if batch_values:
                    self.disk_cache.set_many(batch_values)
                    now = time.time()
                    with self._lock:
                        for key, value in batch_values.items():
                            self._memory_set(key, value, now)
                    found.update(batch_values)
                    self.stats["livePoints"] += len(batch_values)
            except Exception as exc:  # noqa: BLE001 - 外部高程失败显式降级为无高程
                logger.warning("DEM 高程查询失败（降级为无高程/OSM incline 标签）：%s: %s", type(exc).__name__, exc)
                self.stats["failedRequests"] += 1
                self._failure_until = time.monotonic() + self.failure_cooldown_seconds
                return


__all__ = [
    "DEFAULT_ELEVATION_API_URL",
    "DEFAULT_ELEVATION_CACHE_DIR",
    "ELEVATION_BATCH_SIZE",
    "ElevationDiskCache",
    "ElevationProvider",
    "elevation_key",
]
