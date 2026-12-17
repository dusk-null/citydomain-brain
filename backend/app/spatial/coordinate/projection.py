"""WGS84 与区域米制投影之间的转换（只做投影转换，不做 GCJ-02 纠偏）。"""

from __future__ import annotations

from pyproj import Transformer
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform


def utm_epsg_for_lonlat(lon: float, lat: float) -> int:
    """按经度带与南北半球选择 WGS84 / UTM 米制 EPSG。"""
    zone = int((float(lon) + 180.0) / 6.0) + 1
    zone = max(1, min(60, zone))
    return (32600 if float(lat) >= 0 else 32700) + zone


def metric_epsg_for_geometry(geom_wgs84: BaseGeometry) -> int:
    """用 WGS84 几何的质心选择 UTM 带。质心只用于选带，不用于面积/距离。"""
    centroid = geom_wgs84.centroid
    return utm_epsg_for_lonlat(centroid.x, centroid.y)


def transformer(from_crs: str, to_crs: str) -> Transformer:
    return Transformer.from_crs(from_crs, to_crs, always_xy=True)


def transform_geometry(geom: BaseGeometry, from_crs: str, to_crs: str) -> BaseGeometry:
    tr = transformer(from_crs, to_crs)
    return shapely_transform(tr.transform, geom)


def project_to_metric(geom_wgs84: BaseGeometry, epsg: int | None = None) -> tuple[BaseGeometry, int]:
    chosen = epsg or metric_epsg_for_geometry(geom_wgs84)
    return transform_geometry(geom_wgs84, "EPSG:4326", f"EPSG:{chosen}"), chosen


def unproject_from_metric(geom_metric: BaseGeometry, epsg: int) -> BaseGeometry:
    return transform_geometry(geom_metric, f"EPSG:{epsg}", "EPSG:4326")
