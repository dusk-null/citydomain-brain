"""空间数据标准化：GCJ-02 专用纠偏、坐标统一到 WGS84、按区域裁剪、去重与质量记录。"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from shapely.geometry import Point, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform

from app.domain.dataset import UnifiedDataset
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84, transform_gcj02_to_wgs84
from app.spatial.geometry.validator import geojson_from_shape

_ALLOWED_TYPES: dict[str, tuple[str, ...]] = {
    "ROAD": ("LineString", "MultiLineString"),
    "WATERWAY": ("LineString", "MultiLineString", "Polygon", "MultiPolygon"),
    "BRIDGE_TUNNEL": ("LineString", "MultiLineString"),
    "WALKING_BARRIER": ("LineString", "MultiLineString"),
    "WALKING_CROSSING": ("Point", "MultiPoint"),
}


def _polygonal_or_linear(geom: BaseGeometry, allowed: tuple[str, ...]) -> BaseGeometry | None:
    if geom.is_empty:
        return None
    if geom.geom_type in allowed:
        return geom
    if geom.geom_type == "GeometryCollection":
        parts: list[BaseGeometry] = []
        for part in geom.geoms:
            filtered = _polygonal_or_linear(part, allowed)
            if filtered is not None:
                if filtered.geom_type == "GeometryCollection":
                    parts.extend(filtered.geoms)
                else:
                    parts.append(filtered)
        if not parts:
            return None
        from shapely.ops import unary_union

        try:
            merged = unary_union(parts)
        except Exception:  # noqa: BLE001
            return parts[0]
        if merged.geom_type in allowed:
            return merged
        if merged.geom_type == "GeometryCollection":
            return None
        return merged if merged.geom_type in allowed else parts[0]
    return None


class SpatialNormalizer:
    def normalize_all(
        self,
        datasets: dict[str, UnifiedDataset],
        region_geom_wgs84: BaseGeometry,
        check_cancel: Callable[[], None] | None = None,
    ) -> dict[str, UnifiedDataset]:
        normalized: dict[str, UnifiedDataset] = {}
        for key, dataset in datasets.items():
            if check_cancel is not None:
                check_cancel()
            if dataset.dataset_type in ("PHARMACY_POI", "DEMAND_ANCHOR_POI", "POI"):
                normalized[key] = self._normalize_points(dataset, region_geom_wgs84)
            else:
                normalized[key] = self._normalize_geometry_layer(dataset, region_geom_wgs84)
        return normalized

    # ------------------------------------------------------------------ POIs
    def _normalize_points(self, dataset: UnifiedDataset, region_geom: BaseGeometry) -> UnifiedDataset:
        ds = dataset.model_copy(deep=True)
        source_cs = (ds.source_coordinate_system or "").upper()
        if source_cs not in ("WGS84", "GCJ02"):
            from app.core.exceptions import AppError

            raise AppError(
                "UNSUPPORTED_COORDINATE_SYSTEM",
                f"数据集 {ds.dataset_id} 的坐标体系不明确：{ds.source_coordinate_system}，停止处理而非猜测",
                {"datasetId": ds.dataset_id},
                status_code=422,
            )
        features_out: list[dict[str, Any]] = []
        seen: set[str] = set()
        input_count = 0
        outside = 0
        duplicates = 0
        invalid = 0
        for feature in (ds.geojson or {}).get("features", []):
            geom_dict = feature.get("geometry") or {}
            if geom_dict.get("type") != "Point":
                invalid += 1
                continue
            coords = geom_dict.get("coordinates") or []
            if len(coords) < 2:
                invalid += 1
                continue
            try:
                lng, lat = float(coords[0]), float(coords[1])
            except (TypeError, ValueError):
                invalid += 1
                continue
            if not (math.isfinite(lng) and math.isfinite(lat)) or not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
                invalid += 1
                continue
            input_count += 1
            if source_cs == "GCJ02":
                lng, lat = gcj02_to_wgs84(lng, lat)
            point = Point(lng, lat)
            props = dict(feature.get("properties") or {})
            poi_id = props.get("poiId")
            if poi_id:
                key = f"id:{poi_id}"
            else:
                key = f"name:{props.get('name', '')}|address:{props.get('address', '')}"
            if key in seen:
                duplicates += 1
                continue
            if not region_geom.covers(point):
                outside += 1
                continue
            seen.add(key)
            features_out.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [float(lng), float(lat)]},
                    "properties": props,
                }
            )

        ds.geojson = {"type": "FeatureCollection", "features": features_out}
        ds.feature_count = len(features_out)
        ds.internal_crs = "EPSG:4326"
        if source_cs == "GCJ02":
            ds.transformation_applied = [*ds.transformation_applied, "GCJ02->WGS84（专用偏移转换，逐点）"]
        ds.transformation_applied = [*ds.transformation_applied, "按分析区域几何精确过滤（covers）"]
        ds.clip_applied = True
        notes: list[str] = []
        if outside:
            notes.append(f"按分析区域过滤移除 {outside} 个区域外 POI")
        if duplicates:
            notes.append(f"去重移除 {duplicates} 个重复 POI")
        if invalid:
            notes.append(f"跳过 {invalid} 个无效点要素")
        if notes:
            ds.warnings = [*ds.warnings, *notes]
        if ds.feature_count == 0:
            ds.quality_status = "INSUFFICIENT"
            ds.warnings = [*ds.warnings, f"数据集 {ds.dataset_id} 裁剪后无要素"]
        ds.meta = {
            **ds.meta,
            "inputFeatureCount": input_count,
            "removedOutsideRegion": outside,
            "removedDuplicates": duplicates,
            "skippedInvalid": invalid,
        }
        return ds

    # -------------------------------------------------------- line / polygon
    def _normalize_geometry_layer(self, dataset: UnifiedDataset, region_geom: BaseGeometry) -> UnifiedDataset:
        ds = dataset.model_copy(deep=True)
        source_cs = (ds.source_coordinate_system or "").upper()
        if source_cs not in ("WGS84", "GCJ02"):
            from app.core.exceptions import AppError

            raise AppError(
                "UNSUPPORTED_COORDINATE_SYSTEM",
                f"数据集 {ds.dataset_id} 的坐标体系不明确：{ds.source_coordinate_system}，停止处理而非猜测",
                {"datasetId": ds.dataset_id},
                status_code=422,
            )
        allowed = _ALLOWED_TYPES.get(ds.dataset_type, ("LineString", "MultiLineString", "Polygon", "MultiPolygon"))
        features_out: list[dict[str, Any]] = []
        input_count = 0
        removed = 0
        invalid = 0
        repaired_invalid = 0
        for feature in (ds.geojson or {}).get("features", []):
            input_count += 1
            geom_dict = feature.get("geometry")
            if not geom_dict:
                invalid += 1
                continue
            try:
                geom = shape(geom_dict)
            except Exception:  # noqa: BLE001
                invalid += 1
                continue
            if geom.is_empty:
                invalid += 1
                continue
            if source_cs == "GCJ02":
                geom = shapely_transform(transform_gcj02_to_wgs84, geom)
            try:
                if not geom.is_valid:
                    from shapely.validation import make_valid

                    geom = make_valid(geom)
                    repaired_invalid += 1
                clipped = geom.intersection(region_geom)
            except Exception:  # noqa: BLE001
                invalid += 1
                continue
            clipped = _polygonal_or_linear(clipped, allowed)
            if clipped is None or clipped.is_empty:
                removed += 1
                continue
            features_out.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(clipped),
                    "properties": dict(feature.get("properties") or {}),
                }
            )
        ds.geojson = {"type": "FeatureCollection", "features": features_out}
        ds.feature_count = len(features_out)
        ds.internal_crs = "EPSG:4326"
        transforms = list(ds.transformation_applied)
        if source_cs == "GCJ02":
            transforms.append("GCJ02->WGS84（专用偏移转换）")
            ds.source_crs = "GCJ02"
        transforms.append("按分析区域几何裁剪（intersection）")
        ds.transformation_applied = transforms
        ds.clip_applied = True
        notes: list[str] = []
        if removed:
            notes.append(f"区域裁剪移除 {removed} 个区域外/无交集要素")
        if invalid:
            notes.append(f"跳过 {invalid} 个无效几何要素")
        if repaired_invalid:
            notes.append(f"make_valid 修复 {repaired_invalid} 个无效几何要素（修复后参与区域裁剪）")
            ds.warnings = [*ds.warnings, "部分空间数据几何无效，已按 make_valid 修复；修复可能改变局部边界，请核对地图结果"]
        if notes:
            ds.warnings = [*ds.warnings, *notes]
        if ds.feature_count == 0:
            ds.quality_status = "INSUFFICIENT"
        ds.meta = {
            **ds.meta,
            "inputFeatureCount": input_count,
            "removedByClip": removed,
            "skippedInvalid": invalid,
            "repairedInvalidGeometry": repaired_invalid,
        }
        return ds
