"""工作流节点共享的纯函数（从 nodes.py 拆出，nodes.py 仍按原名重导出以兼容既有引用）。"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import unary_union

from app.spatial.coordinate.projection import project_to_metric

logger = logging.getLogger(__name__)



def _merge_warnings(existing: list[str] | None, *others: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for source in [existing or [], *others]:
        if not source:
            continue
        items = [source] if isinstance(source, str) else list(source)
        for item in items:
            if not item:
                continue
            text = str(item)
            if text not in seen:
                seen.add(text)
                out.append(text)
    return out


def _dataset_points(dataset: Any) -> list[tuple[float, float]]:
    if dataset is None:
        return []
    points: list[tuple[float, float]] = []
    for feature in (dataset.geojson or {}).get("features", []):
        geom = feature.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords = geom.get("coordinates") or []
        if len(coords) >= 2:
            points.append((float(coords[0]), float(coords[1])))
    return points


def _union_metric(dataset: Any, epsg: int) -> Any:
    if dataset is None or not dataset.geojson:
        return None
    geoms = []
    for feature in dataset.geojson.get("features", []):
        geom_dict = feature.get("geometry")
        if not geom_dict:
            continue
        try:
            g = shape(geom_dict)
            if g.is_empty:
                continue
            g_metric, _ = project_to_metric(g, epsg)
            if not g_metric.is_empty and g_metric.is_valid:
                geoms.append(g_metric)
        except Exception:  # noqa: BLE001
            continue
    if not geoms:
        return None
    try:
        return unary_union(geoms)
    except Exception:  # noqa: BLE001
        return None


def _to_metric_points(points: list[tuple[float, float]], epsg: int) -> np.ndarray:
    if not points:
        return np.empty((0, 2), dtype=float)
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    rows = []
    for lng, lat in points:
        x, y = tr.transform(lng, lat)
        rows.append((x, y))
    return np.array(rows, dtype=float)


def _baseline_demand_stats(
    demand_points: list[Any],
    facilities: list[tuple[float, float]],
    epsg: int,
    threshold_meters: float,
) -> tuple[float, float, int, float]:
    """既有药店对需求代理网格的加权覆盖基线（用于仅现状/覆盖-only 场景，不生成候选点）。"""
    if not demand_points:
        return 0.0, 0.0, 0, 0.0
    demand_xy = np.array([(p.x, p.y) for p in demand_points], dtype=float)
    demand_w = np.array([p.weight for p in demand_points], dtype=float)
    total_weight = float(np.sum(demand_w))
    existing_xy = _to_metric_points(facilities, epsg)
    baseline_mask = np.zeros(len(demand_xy), dtype=bool)
    if len(existing_xy):
        radius_sq = threshold_meters * threshold_meters
        for start in range(0, len(demand_xy), 500):
            chunk = demand_xy[start : start + 500]
            diff = chunk[:, None, :] - existing_xy[None, :, :]
            dist_sq = np.sum(diff * diff, axis=2)
            baseline_mask[start : start + 500] = np.any(dist_sq <= radius_sq, axis=1)
    baseline_weight = float(np.sum(demand_w[baseline_mask])) if len(demand_w) else 0.0
    ratio = baseline_weight / total_weight if total_weight > 0 else 0.0
    return total_weight, baseline_weight, int(np.sum(baseline_mask)), ratio


def _needs_water_fallback(effective_mode: str, water_metric: Any, water_meta: dict[str, Any] | None) -> bool:
    """数据完整性策略：仅 provider 明确标记 COMPLETE 且存在精确几何时跳过近似兜底。"""
    completeness = str((water_meta or {}).get("waterCompleteness") or ("UNAVAILABLE" if water_meta is None else "UNKNOWN"))
    return effective_mode == "REAL" and (water_metric is None or completeness != "COMPLETE")
