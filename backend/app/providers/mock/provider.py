"""确定性模拟数据 Provider（MOCK）。

- 仅在用户显式选择 MOCK，或 AUTO 且配置 ALLOW_AUTO_MOCK_FALLBACK=true 并已披露降级时使用。
- 每个数据集 provider="MOCK"、data_mode="MOCK"、quality="DEGRADED"，并带显式警告。
- 以区域几何的质心与面积作为随机种子派生种子，同区域重复分析结果一致。
- 所有点位均为区域内确定性伪随机采样，不代表任何真实地点。
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any

from pyproj import Transformer
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.domain.events import utc_now_iso
from app.domain.provenance import build_provenance
from app.spatial.coordinate.projection import project_to_metric, unproject_from_metric
from app.spatial.geometry.validator import geojson_from_shape

MOCK_LICENSE = {"name": "Mock Data", "attribution": "程序生成（演示用）", "note": "非真实数据，不得用于任何实际决策"}


class MockDataProvider:
    name = "MOCK"

    def _seed(self, region_geom: BaseGeometry, area_m2: float, salt: str) -> int:
        c = region_geom.centroid
        raw = f"{c.x:.5f},{c.y:.5f},{int(round(area_m2 / 1000.0))},{salt}"
        return int.from_bytes(hashlib.sha256(raw.encode()).digest()[:8], "big")

    def _sample_metric_points(self, region_metric: BaseGeometry, count: int, rng: random.Random) -> list[tuple[float, float]]:
        minx, miny, maxx, maxy = region_metric.bounds
        pts: list[tuple[float, float]] = []
        attempts = 0
        max_attempts = max(2000, count * 200)
        while len(pts) < count and attempts < max_attempts:
            attempts += 1
            x = rng.uniform(minx, maxx)
            y = rng.uniform(miny, maxy)
            if region_metric.covers(Point(x, y)):
                pts.append((x, y))
        if len(pts) < count and pts:
            # 极小/极狭长区域兜底：重复现有内部点，仍保持确定性
            i = 0
            while len(pts) < count:
                pts.append(pts[i % len(pts)])
                i += 1
        return pts

    def _points_dataset(
        self,
        *,
        dataset_type: str,
        region_geom: BaseGeometry,
        count: int,
        salt: str,
        id_prefix: str,
        name_prefix: str,
        role: str,
    ) -> UnifiedDataset:
        region_metric, epsg = project_to_metric(region_geom)
        rng = random.Random(self._seed(region_geom, float(region_metric.area), salt))
        pts_metric = self._sample_metric_points(region_metric, count, rng)
        tr_inv = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
        features: list[dict[str, Any]] = []
        for i, (x, y) in enumerate(pts_metric, start=1):
            lng, lat = tr_inv.transform(x, y)
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [float(lng), float(lat)]},
                    "properties": {
                        "poiId": f"{id_prefix}_{i:03d}",
                        "name": f"{name_prefix}{i}（模拟）",
                        "address": "模拟数据地址（非真实地点）",
                        "type": role,
                        "typecode": "MOCK",
                        "mock": True,
                    },
                }
            )
        warning = f"模拟数据（MOCK）：{name_prefix}点位为程序生成，不代表任何真实地点或人口分布"
        return UnifiedDataset(
            dataset_id=make_dataset_id("MOCK", dataset_type),
            dataset_type=dataset_type,
            provider="MOCK",
            data_mode="MOCK",
            source_crs="EPSG:4326",
            source_coordinate_system="WGS84",
            internal_crs="EPSG:4326",
            transformation_applied=[],
            feature_count=len(features),
            quality_status="DEGRADED",
            warnings=[warning],
            license_metadata=dict(MOCK_LICENSE),
            raw_reference=f"mock://{salt}",
            geojson={"type": "FeatureCollection", "features": features},
            meta={
                "provenance": build_provenance(
                    data_source="MOCK_GENERATOR", retrieval_method="MOCK_SYNTHETIC", retrieval_status="SIMULATED",
                    fetched_at=utc_now_iso(), completeness="SYNTHETIC", degradation_reason=warning,
                )
            },
        )

    def fetch_pharmacies(self, region_geom: BaseGeometry, facility_label: str = "药店") -> UnifiedDataset:
        area = float(project_to_metric(region_geom)[0].area)
        area_km2 = area / 1_000_000.0
        count = max(5, min(16, int(area_km2 * 0.35) + 5))
        return self._points_dataset(
            dataset_type="PHARMACY_POI",
            region_geom=region_geom,
            count=count,
            salt="mock-pharmacies-v1",
            id_prefix="mock_pharm",
            name_prefix=f"模拟{facility_label or '药店'}",
            role="pharmacy",
        )

    def fetch_demand_anchors(self, region_geom: BaseGeometry) -> UnifiedDataset:
        area = float(project_to_metric(region_geom)[0].area)
        area_km2 = area / 1_000_000.0
        count = max(15, min(80, int(area_km2 * 1.0) + 15))
        ds = self._points_dataset(
            dataset_type="DEMAND_ANCHOR_POI",
            region_geom=region_geom,
            count=count,
            salt="mock-demand-anchors-v1",
            id_prefix="mock_anchor",
            name_prefix="模拟住宅小区",
            role="residential_anchor",
        )
        ds.warnings = ["模拟数据（MOCK）：需求锚点为程序生成，不代表真实住宅或人口分布"]
        return ds

    def fetch_environment(self, region_geom: BaseGeometry) -> dict[str, UnifiedDataset]:
        region_metric, epsg = project_to_metric(region_geom)
        minx, miny, maxx, maxy = region_metric.bounds
        area = float(region_metric.area)
        warnings_base = ["模拟数据（MOCK）：环境要素为程序生成，仅用于演示，不代表真实地理事实"]
        rng = random.Random(self._seed(region_geom, area, "mock-env-v1"))

        # 模拟道路：近似规则网格线，裁剪到区域
        road_features: list[dict[str, Any]] = []
        span_x, span_y = maxx - minx, maxy - miny
        for i in range(1, 5):
            x = minx + span_x * i / 5 + rng.uniform(-span_x * 0.02, span_x * 0.02)
            line = LineString([(x, miny - 100), (x, maxy + 100)]).intersection(region_metric)
            for part in self._line_parts(line):
                geom_wgs = unproject_from_metric(part, epsg)
                road_features.append(
                    {
                        "type": "Feature",
                        "geometry": geojson_from_shape(geom_wgs),
                        "properties": {"name": f"模拟道路{i}（南北向）", "highway": "residential", "mock": True},
                    }
                )
        for i in range(1, 5):
            y = miny + span_y * i / 5 + rng.uniform(-span_y * 0.02, span_y * 0.02)
            line = LineString([(minx - 100, y), (maxx + 100, y)]).intersection(region_metric)
            for part in self._line_parts(line):
                geom_wgs = unproject_from_metric(part, epsg)
                road_features.append(
                    {
                        "type": "Feature",
                        "geometry": geojson_from_shape(geom_wgs),
                        "properties": {"name": f"模拟道路{i + 4}（东西向）", "highway": "residential", "mock": True},
                    }
                )

        # 模拟水体：区域内部的一个圆润水面
        rp = region_metric.representative_point()
        radius = max(30.0, math.sqrt(area) * 0.055)
        margin = max(10.0, math.sqrt(area) * 0.02)
        water = Point(rp.x, rp.y).buffer(radius, quad_segs=16).intersection(region_metric.buffer(-margin))
        if water.is_empty:
            water = Point(rp.x, rp.y).buffer(radius, quad_segs=16).intersection(region_metric)
        water_features: list[dict[str, Any]] = []
        if not water.is_empty:
            water_features.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(unproject_from_metric(water, epsg)),
                    "properties": {"name": "模拟水体", "kind": "water_area", "mock": True},
                }
            )
        bridge_features: list[dict[str, Any]] = []
        if not water.is_empty:
            wb = water.bounds
            wy = (wb[1] + wb[3]) / 2
            bridge_line = LineString([(wb[0] - 40, wy), (wb[2] + 40, wy)])
            bridge_features.append(
                {
                    "type": "Feature",
                    "geometry": geojson_from_shape(unproject_from_metric(bridge_line, epsg)),
                    "properties": {"name": "模拟桥梁", "kind": "bridge", "highway": "residential", "mock": True},
                }
            )

        def make_ds(dataset_type: str, features: list[dict[str, Any]], warning: str) -> UnifiedDataset:
            return UnifiedDataset(
                dataset_id=make_dataset_id("MOCK", dataset_type),
                dataset_type=dataset_type,
                provider="MOCK",
                data_mode="MOCK",
                source_crs="EPSG:4326",
                source_coordinate_system="WGS84",
                internal_crs="EPSG:4326",
                feature_count=len(features),
                quality_status="DEGRADED",
                warnings=[warning],
                license_metadata=dict(MOCK_LICENSE),
                raw_reference=f"mock://{dataset_type.lower()}",
                geojson={"type": "FeatureCollection", "features": features},
                meta={
                    "provenance": build_provenance(
                        data_source="MOCK_GENERATOR", retrieval_method="MOCK_SYNTHETIC", retrieval_status="SIMULATED",
                        fetched_at=utc_now_iso(), completeness="SYNTHETIC", degradation_reason=warning,
                    )
                },
            )

        return {
            "roads": make_ds("ROAD", road_features, warnings_base[0]),
            "waterways": make_ds(
                "WATERWAY",
                water_features,
                "模拟数据（MOCK）：水体为程序生成" + ("（未能生成水体要素）" if not water_features else ""),
            ),
            "bridges": make_ds(
                "BRIDGE_TUNNEL",
                bridge_features,
                "模拟数据（MOCK）：桥梁为程序生成" + ("（未生成桥梁）" if not bridge_features else ""),
            ),
        }

    @staticmethod
    def _line_parts(geom: BaseGeometry) -> list[BaseGeometry]:
        if geom.is_empty:
            return []
        if geom.geom_type in ("LineString", "MultiLineString", "Polygon", "MultiPolygon"):
            return [geom]
        if geom.geom_type == "GeometryCollection":
            return [g for g in geom.geoms if g.geom_type in ("LineString", "MultiLineString", "Polygon", "MultiPolygon") and not g.is_empty]
        return []
