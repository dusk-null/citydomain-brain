"""需求代理网格生成。

没有可靠人口栅格/统计数据时，用规则网格上的“需求代理权重”表示相对需求强弱：
- 无需求锚点 POI：每个网格像元权重均为 1（UNIFORM_GRID），仅表示空间面积占比；
- 有需求锚点 POI（如住宅小区，来自真实数据源）：按阈值半径内锚点数量对权重做线性归一化，
  权重范围 [weight_floor, 1]（ANCHOR_POI_DENSITY_PROXY）。

无论哪种方式都只是“需求代理估计”，不是真实人口覆盖率，不得如此表述。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import numpy as np
from pyproj import Transformer
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from app.spatial.coordinate.projection import project_to_metric

BASIS_UNIFORM = "UNIFORM_GRID"
BASIS_ANCHOR = "ANCHOR_POI_DENSITY_PROXY"


@dataclass
class DemandPoint:
    index: int
    demandId: str
    x: float
    y: float
    lng: float
    lat: float
    weight: float
    anchor_count: int = 0


@dataclass
class DemandGrid:
    points: list[DemandPoint]
    spacing_meters: float
    metric_epsg: int
    basis: str
    basis_label: str
    total_weight: float
    anchor_count: int
    warnings: list[str] = field(default_factory=list)


def _grid_points(region_metric: BaseGeometry, spacing: float) -> list[tuple[float, float]]:
    minx, miny, maxx, maxy = region_metric.bounds
    points: list[tuple[float, float]] = []
    x = minx + spacing / 2.0
    while x <= maxx:
        y = miny + spacing / 2.0
        while y <= maxy:
            if region_metric.covers(Point(x, y)):
                points.append((x, y))
            y += spacing
        x += spacing
    return points


def generate_demand_grid(
    region_wgs84: BaseGeometry,
    *,
    spacing_meters: float = 250.0,
    max_points: int = 2000,
    anchors_lnglat: Iterable[tuple[float, float]] | None = None,
    anchor_influence_radius_meters: float = 800.0,
    weight_floor: float = 0.25,
    anchor_source_label: str | None = None,
    epsg: int | None = None,
    check_cancel: Callable[[], None] | None = None,
) -> DemandGrid:
    if spacing_meters <= 0:
        raise ValueError("demand grid spacing must be positive")
    region_metric, chosen_epsg = project_to_metric(region_wgs84, epsg)
    area = float(region_metric.area)
    # 自适应间距，保证点数不超过上限（确定性）
    spacing = max(float(spacing_meters), math.sqrt(area / max(1, max_points)) * 1.02)
    pts: list[tuple[float, float]] = []
    for _ in range(12):
        pts = _grid_points(region_metric, spacing)
        if len(pts) <= max_points:
            break
        spacing *= 1.08
    if len(pts) > max_points:
        # 极端形状兜底：均匀抽样
        step = len(pts) / max_points
        pts = [pts[int(i * step)] for i in range(max_points)]
    if check_cancel is not None:
        check_cancel()

    anchor_list = list(anchors_lnglat or [])
    anchor_xy: list[tuple[float, float]] = []
    if anchor_list:
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{chosen_epsg}", always_xy=True)
        for lng, lat in anchor_list:
            x, y = tr.transform(float(lng), float(lat))
            if math.isfinite(x) and math.isfinite(y):
                anchor_xy.append((x, y))
    anchor_count = len(anchor_xy)
    anchor_xy_np = np.array(anchor_xy, dtype=float) if anchor_xy else np.empty((0, 2), dtype=float)
    pts_np = np.array(pts, dtype=float) if pts else np.empty((0, 2), dtype=float)

    counts = np.zeros(len(pts), dtype=int)
    if anchor_count > 0 and len(pts) > 0:
        # 每点计算半径内锚点数
        radius_sq = anchor_influence_radius_meters * anchor_influence_radius_meters
        for i in range(0, len(pts_np), 500):
            chunk = pts_np[i : i + 500]
            diff = chunk[:, None, :] - anchor_xy_np[None, :, :]
            dist_sq = np.sum(diff * diff, axis=2)
            counts[i : i + 500] = np.sum(dist_sq <= radius_sq, axis=1)
    max_count = int(counts.max()) if len(counts) else 0
    basis = BASIS_ANCHOR if anchor_count > 0 else BASIS_UNIFORM
    basis_label = (
        (anchor_source_label or "真实 AMap 居住类 POI 密度代理（住宅小区/住宅区/公寓等，非人口数据）")
        if anchor_count > 0
        else "均匀代理网格（无需求/人口数据，不代表真实人口分布）"
    )

    warnings: list[str] = []
    if anchor_count == 0:
        warnings.append("未获取到需求锚点 POI：需求代理退化为均匀网格，仅能表示面积口径，不代表真实人口分布")
    elif max_count == 0:
        warnings.append("需求锚点 POI 未落入任何网格影响半径：权重退化为下限，需求代理区分度有限")
    if len(pts) < 10:
        warnings.append("需求代理网格点数较少，代理需求估计不稳定")

    tr_inv = Transformer.from_crs(f"EPSG:{chosen_epsg}", "EPSG:4326", always_xy=True)
    points: list[DemandPoint] = []
    total_weight = 0.0
    for i, (x, y) in enumerate(pts):
        if anchor_count > 0 and max_count > 0:
            w = weight_floor + (1.0 - weight_floor) * (float(counts[i]) / max_count)
        else:
            w = 1.0
        w = round(float(w), 6)
        lng, lat = tr_inv.transform(x, y)
        points.append(
            DemandPoint(
                index=i,
                demandId=f"demand_{i + 1:04d}",
                x=float(x),
                y=float(y),
                lng=float(lng),
                lat=float(lat),
                weight=w,
                anchor_count=int(counts[i]),
            )
        )
        total_weight += w
    return DemandGrid(
        points=points,
        spacing_meters=float(spacing),
        metric_epsg=chosen_epsg,
        basis=basis,
        basis_label=basis_label,
        total_weight=round(total_weight, 6),
        anchor_count=anchor_count,
        warnings=warnings,
    )
