"""欧氏距离覆盖（Buffer/Union/Intersection），全部在区域 UTM 米制投影下计算。

口径：
- 服务范围 = 区域内所有药店以 serviceThresholdMeters 为半径的圆缓冲区并集，裁剪到分析区域；
- 面积覆盖率 = 覆盖区面积 / 分析区域面积（分析区域为分母）；
- 欧氏距离 ≠ 真实道路可达性/步行时间，输出必须明确标注。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from pyproj import Transformer
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.spatial.coordinate.projection import project_to_metric, unproject_from_metric

ALGORITHM_NAME = "EUCLIDEAN_BUFFER_UNION"
ALGORITHM_VERSION = "1.0.0"


class CoverageError(RuntimeError):
    """覆盖分析失败（映射为 SPATIAL_ANALYSIS_FAILED）。"""


@dataclass
class CoverageResult:
    metric_epsg: int
    threshold_meters: float
    region_area_square_meters: float
    covered_area_square_meters: float
    uncovered_area_square_meters: float
    area_coverage_ratio: float
    facility_count: int
    facility_buffer_count: int
    region_metric: BaseGeometry
    coverage_metric: BaseGeometry
    uncovered_metric: BaseGeometry
    buffer_resolution: int
    metric_bounds: tuple[float, float, float, float]

    def metrics(self) -> dict:
        return {
            "areaCoverageRatio": round(self.area_coverage_ratio, 6),
            "coveredAreaSquareMeters": round(self.covered_area_square_meters, 2),
            "uncoveredAreaSquareMeters": round(self.uncovered_area_square_meters, 2),
            "regionAreaSquareMeters": round(self.region_area_square_meters, 2),
            "facilityCount": self.facility_count,
            "thresholdMeters": self.threshold_meters,
            "distanceType": "EUCLIDEAN",
            "denominator": "分析区域面积（平方米，UTM 米制投影）",
            "method": "以每家既有设施为圆心生成服务半径缓冲区，取并集后与区域求交；未覆盖区为区域与并集之差",
            "algorithmName": ALGORITHM_NAME,
            "algorithmVersion": ALGORITHM_VERSION,
            "metricCrs": f"EPSG:{self.metric_epsg}",
            "coverageGeometryType": self.coverage_metric.geom_type,
            "uncoveredGeometryType": self.uncovered_metric.geom_type,
        }


def _facility_metric_points(facilities_lnglat: Iterable[tuple[float, float]], epsg: int) -> list[Point]:
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    points: list[Point] = []
    for lng, lat in facilities_lnglat:
        x, y = tr.transform(float(lng), float(lat))
        points.append(Point(x, y))
    return points


def analyze_euclidean_coverage(
    region_wgs84: BaseGeometry,
    facilities_lnglat: Iterable[tuple[float, float]],
    threshold_meters: float,
    *,
    epsg: int | None = None,
    buffer_resolution: int = 16,
    check_cancel: Callable[[], None] | None = None,
) -> CoverageResult:
    if threshold_meters <= 0:
        raise CoverageError("服务半径必须大于 0")
    region_metric, chosen_epsg = project_to_metric(region_wgs84, epsg)
    if not region_metric.is_valid:
        raise CoverageError("区域投影后的几何无效")
    region_area = float(region_metric.area)
    if region_area <= 0:
        raise CoverageError("区域面积必须大于 0")

    facility_points = _facility_metric_points(facilities_lnglat, chosen_epsg)
    buffers: list[BaseGeometry] = []
    for index, point in enumerate(facility_points):
        if check_cancel is not None and index % 20 == 0:
            check_cancel()
        buffers.append(point.buffer(threshold_meters, quad_segs=buffer_resolution))
    if check_cancel is not None:
        check_cancel()

    if not buffers:
        coverage_metric = Point(0, 0).buffer(0)  # 空几何
        uncovered_metric = region_metric
    else:
        union = unary_union(buffers)
        coverage_metric = region_metric.intersection(union)
        uncovered_metric = region_metric.difference(union)

    covered_area = min(region_area, max(0.0, float(coverage_metric.area)))
    uncovered_area = max(0.0, region_area - covered_area)
    # 统一 uncovered 面积与 uncovered 几何一致：用差集计算
    if uncovered_metric.is_empty:
        uncovered_area = 0.0
        covered_area = region_area
    else:
        uncovered_area = min(region_area, max(0.0, float(uncovered_metric.area)))
        covered_area = max(0.0, region_area - uncovered_area)
    ratio = covered_area / region_area
    ratio = max(0.0, min(1.0, ratio))

    return CoverageResult(
        metric_epsg=chosen_epsg,
        threshold_meters=float(threshold_meters),
        region_area_square_meters=region_area,
        covered_area_square_meters=covered_area,
        uncovered_area_square_meters=uncovered_area,
        area_coverage_ratio=ratio,
        facility_count=len(facility_points),
        facility_buffer_count=len(buffers),
        region_metric=region_metric,
        coverage_metric=coverage_metric,
        uncovered_metric=uncovered_metric,
        buffer_resolution=buffer_resolution,
        metric_bounds=tuple(float(v) for v in region_metric.bounds),
    )


def coverage_layers_wgs84(result: CoverageResult) -> tuple[BaseGeometry, BaseGeometry]:
    """以 WGS84 返回覆盖区与未覆盖区几何，用于 GeoJSON 图层。"""
    coverage = unproject_from_metric(result.coverage_metric, result.metric_epsg)
    uncovered = unproject_from_metric(result.uncovered_metric, result.metric_epsg)
    return coverage, uncovered
