"""OSM 拉取结果磁盘缓存：跨进程/重启复用 Overpass 响应，受 TTL 与条目上限约束。

- 每个 bbox 一个 JSON 文件（原子写入，避免半截文件）；文件内记录 wall-clock 时间戳用于 TTL 判断。
- 只缓存真实的 UnifiedDataset 数据；读取到损坏/过期/缺字段文件时静默清理并回退为未命中。
- 不缓存失败或空结果（由上层显式披露降级，不把失败写进缓存）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

from app.domain.dataset import UnifiedDataset

logger = logging.getLogger(__name__)


class OsmDiskCache:
    def __init__(self, directory: Path, *, ttl_seconds: float, max_entries: int) -> None:
        self.directory = Path(directory)
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        # 目录延迟到首次写入时创建：仅读/未命中时不产生空目录副作用

    def _path(self, bbox: tuple[float, float, float, float]) -> Path:
        key = ",".join(f"{float(v):.6f}" for v in bbox)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return self.directory / f"osm_{digest}.json"

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def get(self, bbox: tuple[float, float, float, float]) -> dict[str, UnifiedDataset] | None:
        if self.ttl_seconds <= 0:
            return None
        path = self._path(bbox)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            stored_at = float(payload["storedAt"])
            raw_datasets = payload["datasets"]
        except FileNotFoundError:
            return None
        except Exception as exc:  # noqa: BLE001 - 损坏文件不阻断实时拉取
            logger.debug("OSM 磁盘缓存文件损坏，已清理 %s：%s", path.name, exc)
            self._remove(path)
            return None
        if time.time() - stored_at > self.ttl_seconds:
            self._remove(path)
            return None
        try:
            datasets = {str(key): UnifiedDataset.model_validate(value) for key, value in raw_datasets.items()}
        except Exception as exc:  # noqa: BLE001
            logger.debug("OSM 磁盘缓存数据结构不兼容，已清理 %s：%s", path.name, exc)
            self._remove(path)
            return None
        return datasets or None

    def set(self, bbox: tuple[float, float, float, float], result: dict[str, UnifiedDataset]) -> None:
        if self.ttl_seconds <= 0 or not result:
            return
        # 只落盘真实数据集；测试替身/异常值直接跳过，不影响内存缓存
        if not all(isinstance(item, UnifiedDataset) for item in result.values()):
            return
        try:
            payload = {
                "bbox": [float(v) for v in bbox],
                "storedAt": time.time(),
                "datasets": {key: item.model_dump(mode="json") for key, item in result.items()},
            }
            encoded = json.dumps(payload, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 - 缓存写入失败只降级为不缓存
            logger.warning("OSM 磁盘缓存序列化失败，已跳过：%s", exc)
            return
        with self._lock:
            path = self._path(bbox)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                tmp.write_text(encoded, encoding="utf-8")
                os.replace(tmp, path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("OSM 磁盘缓存写入失败，已跳过：%s", exc)
                self._remove(tmp)
                return
            self._prune()

    def _prune(self) -> None:
        try:
            files = sorted(self.directory.glob("osm_*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        except OSError:
            return
        for stale in files[self.max_entries :]:
            self._remove(stale)

    def stats(self) -> dict[str, int]:
        try:
            files = list(self.directory.glob("osm_*.json"))
            total = sum(item.stat().st_size for item in files)
        except OSError:
            return {"entries": 0, "bytes": 0}
        return {"entries": len(files), "bytes": total}

    def clear(self) -> None:
        with self._lock:
            for path in self.directory.glob("osm_*.json"):
                self._remove(path)
