"""区域用例：地理编码、行政边界、地址缓冲、用户绘制标准化与存储。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from pyproj import Transformer
from shapely.geometry import Point
from shapely.ops import transform as shapely_transform

from app.application.ports import GeocoderPort, RegionStorePort
from app.core.exceptions import AppError
from app.domain.enums import CoordinateSystem, RegionType
from app.domain.events import utc_now_iso
from app.domain.region import RegionRecord
from app.spatial.coordinate.gcj02 import transform_gcj02_to_wgs84
from app.spatial.coordinate.projection import project_to_metric, unproject_from_metric, utm_epsg_for_lonlat
from app.spatial.geometry.validator import (
    GeometryValidationError,
    geojson_from_shape,
    normalize_geometry,
    shape_from_geojson,
)


class RegionService:
    def __init__(self, store: RegionStorePort, amap: GeocoderPort) -> None:
        self.store = store
        self.amap = amap

    # ---------------------------------------------------------------- common
    def get_region(self, region_id: str) -> RegionRecord:
        region = self.store.get_region(region_id)
        if region is None:
            raise AppError("REGION_NOT_FOUND", f"区域不存在或已过期：{region_id}", {"regionId": region_id}, 404)
        return region

    @staticmethod
    def _normalize_or_raise(geometry: dict[str, Any]):
        try:
            return normalize_geometry(geometry)
        except GeometryValidationError as exc:
            raise AppError("INVALID_GEOMETRY", str(exc), status_code=400) from exc

    # --------------------------------------------------------------- geocode
    def geocode(self, address: str, city: str | None = None) -> dict[str, Any]:
        address = (address or "").strip()
        if not address:
            raise AppError("INVALID_REQUEST", "地址不能为空", status_code=400)
        return self.amap.geocode(address, city).api_dump()

    # --------------------------------------------------------------- drawing
    def create_drawing(self, geometry: dict[str, Any], coordinate_system: str) -> RegionRecord:
        cs = (coordinate_system or "").strip().upper()
        if cs not in (CoordinateSystem.WGS84.value, CoordinateSystem.GCJ02.value):
            raise AppError(
                "UNSUPPORTED_COORDINATE_SYSTEM",
                f"不支持的坐标体系：{coordinate_system}；仅支持 WGS84 或 GCJ02",
                {"coordinateSystem": coordinate_system, "supported": ["WGS84", "GCJ02"]},
                status_code=400,
            )
        first = self._normalize_or_raise(geometry)
        repairs = list(first.repairs)
        warnings = list(first.warnings)
        geom = shape_from_geojson(first.geometry)
        transforms: list[str] = []
        if cs == "GCJ02":
            geom = shapely_transform(transform_gcj02_to_wgs84, geom)
            transforms.append("GCJ02->WGS84（专用偏移转换，禁止重复偏移）")
            final = self._normalize_or_raise(geojson_from_shape(geom))
            repairs.extend(final.repairs)
            warnings.extend(final.warnings)
        else:
            final = first
            transforms.append("内部交换坐标 WGS84（EPSG:4326），无需偏移纠正")
        transforms.append(f"WGS84->EPSG:{final.metric_epsg}（UTM 米制投影，仅用于面积/距离计算）")

        region = RegionRecord(
            regionId=f"region_{uuid.uuid4().hex[:12]}",
            regionType=RegionType.USER_DRAWING,
            geometryType=final.geometry_type,
            geometry=final.geometry,
            metricCrs=f"EPSG:{final.metric_epsg}",
            source="USER",
            sourceCoordinateSystem=cs,
            sourceCrs="GCJ02" if cs == "GCJ02" else "EPSG:4326",
            transformationApplied=transforms,
            repairOperations=repairs,
            warnings=warnings,
            areaSquareMeters=round(final.area_square_meters, 2),
            centroid=[round(final.centroid[0], 8), round(final.centroid[1], 8)],
            bbox=[round(v, 8) for v in final.bbox],
            vertexCount=final.vertex_count,
            sourceProvider="USER",
            createdAt=utc_now_iso(),
        )
        self.store.add_region(region)
        return region

    # ---------------------------------------------------------- administrative
    def create_administrative(self, name: str, city: str | None, level: str) -> RegionRecord:
        district = self.amap.fetch_district(name, city, level)
        try:
            geom_gcj = shape_from_geojson(district.geometry)
            geom_wgs = shapely_transform(transform_gcj02_to_wgs84, geom_gcj)
            normalized = normalize_geometry(geojson_from_shape(geom_wgs))
        except GeometryValidationError as exc:
            raise AppError("INVALID_GEOMETRY", f"行政区边界标准化失败：{exc}", status_code=502) from exc
        warnings = ["行政区边界来源为高德地图（GCJ-02），已按专用偏移算法转换为内部 WGS84；边界为概化边界，仅供分析参考"]
        region = RegionRecord(
            regionId=f"region_{uuid.uuid4().hex[:12]}",
            regionType=RegionType.ADMINISTRATIVE,
            geometryType=normalized.geometry_type,
            geometry=normalized.geometry,
            metricCrs=f"EPSG:{normalized.metric_epsg}",
            source="AMAP",
            sourceCoordinateSystem="GCJ02",
            sourceCrs="GCJ02",
            transformationApplied=[
                "GCJ02->WGS84（专用偏移转换）",
                f"WGS84->EPSG:{normalized.metric_epsg}（UTM 米制投影，仅用于面积计算）",
            ],
            repairOperations=normalized.repairs,
            warnings=warnings + normalized.warnings,
            areaSquareMeters=round(normalized.area_square_meters, 2),
            centroid=[round(normalized.centroid[0], 8), round(normalized.centroid[1], 8)],
            bbox=[round(v, 8) for v in normalized.bbox],
            vertexCount=normalized.vertex_count,
            name=district.name,
            city=city or None,
            adcode=district.adcode or None,
            sourceProvider="AMAP",
            createdAt=utc_now_iso(),
        )
        self.store.add_region(region)
        return region

    # ------------------------------------------------------------ address buffer
    def create_address_buffer(self, address: str, city: str | None, radius_meters: float) -> RegionRecord:
        if not (0 < radius_meters <= 50_000):
            raise AppError("INVALID_REQUEST", "radiusMeters 必须在 (0, 50000] 范围内", status_code=400)
        geo = self.amap.geocode(address, city)
        wgs_lng, wgs_lat = transform_gcj02_to_wgs84(geo.longitude, geo.latitude)
        epsg = utm_epsg_for_lonlat(wgs_lng, wgs_lat)
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        x, y = tr.transform(wgs_lng, wgs_lat)
        buffer_metric = Point(x, y).buffer(radius_meters, quad_segs=32)
        geom_wgs = unproject_from_metric(buffer_metric, epsg)
        normalized = self._normalize_or_raise(geojson_from_shape(geom_wgs))
        region = RegionRecord(
            regionId=f"region_{uuid.uuid4().hex[:12]}",
            regionType=RegionType.ADDRESS_BUFFER,
            geometryType=normalized.geometry_type,
            geometry=normalized.geometry,
            metricCrs=f"EPSG:{epsg}",
            source="AMAP",
            sourceCoordinateSystem="GCJ02",
            sourceCrs="GCJ02",
            transformationApplied=[
                "GCJ02->WGS84（专用偏移转换，地理编码点）",
                f"WGS84->EPSG:{epsg}（UTM 米制投影）",
                f"Point.buffer({radius_meters:g} m, quad_segs=32) 在米制 CRS 中构造缓冲区",
                f"EPSG:{epsg}->WGS84 输出标准化 Polygon",
            ],
            repairOperations=normalized.repairs,
            warnings=[
                "缓冲区是以地理编码点为中心、在 UTM 米制投影下构造的欧氏圆，不代表真实道路可达范围",
                *normalized.warnings,
            ],
            areaSquareMeters=round(normalized.area_square_meters, 2),
            centroid=[round(wgs_lng, 8), round(wgs_lat, 8)],
            bbox=[round(v, 8) for v in normalized.bbox],
            vertexCount=normalized.vertex_count,
            # Keep the user's own address phrase as the region title; AMap's formatted
            # address may contain door-distance fragments such as “东门南100米” which
            # must never be mistaken for the 1000m analysis radius.
            name=f"{address.strip()}附近 {float(radius_meters):g} 米",
            city=geo.city or city,
            formattedAddress=geo.formattedAddress,
            adcode=geo.adcode,
            radiusMeters=float(radius_meters),
            sourceProvider="AMAP",
            createdAt=utc_now_iso(),
        )
        self.store.add_region(region)
        return region

    # ------------------------------------------------------- user location buffer
    def resize_buffer_region(self, region_id: str, radius_meters: float) -> RegionRecord:
        """Create a NEW immutable region by re-buffering the same stored WGS84 center.

        The old RegionRecord is never mutated (confirmation tokens bind its regionId).
        No geocoder/Provider call is made; centroid/source metadata are inherited.
        """
        old = self.get_region(region_id)
        try:
            radius = float(radius_meters)
        except (TypeError, ValueError) as exc:
            raise AppError("INVALID_REQUEST", "radiusMeters 必须是数值", status_code=400) from exc
        if not (0 < radius <= 50_000):
            raise AppError("INVALID_REQUEST", "radiusMeters 必须在 (0, 50000] 范围内", status_code=400)
        if old.regionType != RegionType.ADDRESS_BUFFER or old.radiusMeters is None or len(old.centroid) < 2:
            raise AppError(
                "REGION_NOT_RESIZABLE",
                "当前区域不是以地点为中心构造的缓冲区，不能通过分析范围半径直接更新；请指定新的地点和范围或绘制区域。",
                {"regionId": region_id, "regionType": old.regionType.value},
                422,
            )
        lon, lat = float(old.centroid[0]), float(old.centroid[1])
        epsg = utm_epsg_for_lonlat(lon, lat)
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        x, y = tr.transform(lon, lat)
        buffer_metric = Point(x, y).buffer(radius, quad_segs=32)
        geom_wgs = unproject_from_metric(buffer_metric, epsg)
        normalized = self._normalize_or_raise(geojson_from_shape(geom_wgs))
        radius_label = f"{radius:g} 米"
        data = old.model_dump()
        if old.locationSource:
            display_name = old.locationName or old.name or "选定地点"
            data["name"] = f"{display_name}附近 {radius_label}"
            data["formattedAddress"] = f"{display_name}附近 {radius_label}"
        elif old.regionType == RegionType.ADDRESS_BUFFER:
            # 地址缓冲名称形如“深圳大学附近 3000 米”；改范围半径后必须同步替换标题里的
            # 半径后缀，否则确认卡/回执会出现“名称 3000 米、分析范围半径 1000 米”的自相矛盾。
            old_name = (old.name or "").strip()
            base = re.sub(r"附近\s*\d+(?:\.\d+)?\s*(?:米|m|M|公里|千米|km|KM|Km)\s*$", "", old_name).strip()
            if base and base != old_name:
                data["name"] = f"{base}附近 {radius_label}"
            elif old_name:
                data["name"] = f"{old_name.rstrip('）)').rstrip('（(')}（{radius_label}）"
        data.update(
            {
                "regionId": f"region_{uuid.uuid4().hex[:12]}",
                "geometryType": normalized.geometry_type,
                "geometry": normalized.geometry,
                "metricCrs": f"EPSG:{epsg}",
                "areaSquareMeters": round(normalized.area_square_meters, 2),
                "centroid": [round(lon, 8), round(lat, 8)],
                "bbox": [round(v, 8) for v in normalized.bbox],
                "vertexCount": normalized.vertex_count,
                "radiusMeters": radius,
                "repairOperations": normalized.repairs,
                "warnings": [
                    "由既有地点中心与新的范围半径重新构造欧氏圆缓冲区；原区域记录保持不变",
                    *normalized.warnings,
                ],
                "createdAt": utc_now_iso(),
                "transformationApplied": [
                    "继承既有区域的 WGS84 中心/名称/来源元数据（不重新调用地理编码）",
                    f"WGS84->EPSG:{epsg}（UTM 米制投影）",
                    f"Point.buffer({radius:g} m, quad_segs=32) 在米制 CRS 中重新构造缓冲区",
                    f"EPSG:{epsg}->WGS84 输出标准化 Polygon",
                ],
            }
        )
        new_region = RegionRecord.model_validate(data)
        self.store.add_region(new_region)
        return new_region

    # ------------------------------------------------------- user location buffer
    def create_user_location_buffer(
        self,
        longitude: float,
        latitude: float,
        radius_meters: float,
        accuracy_meters: float = 0.0,
        *,
        location_source: str = "BROWSER_GPS",
        location_name: str | None = None,
        place_id: str | None = None,
    ) -> RegionRecord:
        """以选定的 WGS84 当前位置上下文为圆心，在 UTM 米制投影下构造分析缓冲区域。

        坐标只来自浏览器 GPS 或经过验证的选定位置上下文；不调用高德地理编码/默认城市。
        """
        if location_source not in ("BROWSER_GPS", "MAP_POI", "ADDRESS"):
            raise AppError("INVALID_REQUEST", "location_source 无效", status_code=400)
        try:
            lon = float(longitude)
            lat = float(latitude)
            radius = float(radius_meters)
            accuracy = max(0.0, float(accuracy_meters or 0.0))
        except (TypeError, ValueError) as exc:
            raise AppError("INVALID_REQUEST", "当前位置经纬度/半径格式无效", status_code=400) from exc
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise AppError("INVALID_REQUEST", "当前位置经纬度超出有效范围", {"longitude": lon, "latitude": lat}, 400)
        if not (0 < radius <= 50_000):
            raise AppError("INVALID_REQUEST", "radiusMeters 必须在 (0, 50000] 范围内", status_code=400)
        epsg = utm_epsg_for_lonlat(lon, lat)
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        x, y = tr.transform(lon, lat)
        buffer_metric = Point(x, y).buffer(radius, quad_segs=32)
        geom_wgs = unproject_from_metric(buffer_metric, epsg)
        normalized = self._normalize_or_raise(geojson_from_shape(geom_wgs))
        radius_label = f"{radius:g} 米"
        if location_source == "BROWSER_GPS":
            display_name = "我的真实位置"
            warnings = [
                "分析区域基于浏览器/设备定位坐标构造的欧氏圆，不代表真实道路可达范围或行政区边界",
                "浏览器定位精度受设备 GPS/WiFi/网络环境影响"
                + (f"（前端上报精度约 ±{accuracy:g} 米）" if accuracy > 0 else ""),
            ]
            accuracy_value: float | None = accuracy
        else:
            display_name = (location_name or "选定地点").strip() or "选定地点"
            source_label = "用户明确选定的地图地点" if location_source == "MAP_POI" else "用户提供的地址"
            warnings = [
                f"分析区域基于{source_label}坐标构造的欧氏圆，不代表真实道路可达范围或行政区边界",
                f"位置来源：{source_label}（非浏览器 GPS）",
            ]
            accuracy_value = None
        warnings = [*warnings, *normalized.warnings]
        region = RegionRecord(
            regionId=f"region_{uuid.uuid4().hex[:12]}",
            regionType=RegionType.ADDRESS_BUFFER,
            geometryType=normalized.geometry_type,
            geometry=normalized.geometry,
            metricCrs=f"EPSG:{epsg}",
            source="USER_LOCATION",
            sourceProvider="USER_LOCATION",
            locationSource=location_source,
            locationName=display_name,
            locationAccuracyMeters=accuracy_value,
            placeId=place_id,
            sourceCoordinateSystem="WGS84",
            sourceCrs="EPSG:4326",
            transformationApplied=[
                f"当前位置上下文 {location_source} WGS84（EPSG:4326）",
                f"WGS84->EPSG:{epsg}（UTM 米制投影）",
                f"Point.buffer({radius:g} m, quad_segs=32) 在米制 CRS 中构造缓冲区",
                f"EPSG:{epsg}->WGS84 输出标准化 Polygon",
            ],
            repairOperations=normalized.repairs,
            warnings=warnings,
            areaSquareMeters=round(normalized.area_square_meters, 2),
            centroid=[round(lon, 8), round(lat, 8)],
            bbox=[round(v, 8) for v in normalized.bbox],
            vertexCount=normalized.vertex_count,
            name=f"{display_name}附近 {radius_label}",
            formattedAddress=f"{display_name}附近 {radius_label}",
            radiusMeters=radius,
            createdAt=utc_now_iso(),
        )
        self.store.add_region(region)
        return region


__all__ = ["RegionService", "project_to_metric"]
