"""地图数据获取用例：统一管理 AMap / OSM / MOCK 与 REAL / MOCK 数据模式。

数据模式语义（01/02 号文档）：
- REAL：只使用真实数据；所需数据获取失败即失败，绝不静默切换 MOCK。
- MOCK：显式使用模拟数据，事件/日志/结果元数据全链路标识 MOCK。
（AUTO / 优先真实 模式及自动降级逻辑已移除：REAL 失败显式失败，不会静默改用 MOCK。）
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.application.ports import AmapPoiPort, MockMapDataPort, OsmEnvironmentPort
from app.core.config import Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset
from app.domain.enums import DataMode
from app.domain.provenance import provenance_from_meta
from app.domain.region import RegionRecord
from app.spatial.coordinate.gcj02 import wgs84_to_gcj02

logger = logging.getLogger(__name__)


@dataclass
class AcquisitionOutcome:
    requested_mode: DataMode
    effective_mode: DataMode
    datasets: dict[str, UnifiedDataset]
    network_stats: dict[str, Any] | None = None
    network_diagnostics_reason: str | None = None
    warnings: list[str] = field(default_factory=list)
    fallback: dict[str, Any] | None = None
    timings: dict[str, float] = field(default_factory=dict)


def bbox_wgs84_to_gcj02(bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    minx, miny, maxx, maxy = bbox
    corners = [(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy)]
    converted = [wgs84_to_gcj02(x, y) for x, y in corners]
    xs = [c[0] for c in converted]
    ys = [c[1] for c in converted]
    return (min(xs), min(ys), max(xs), max(ys))


class MapDataService:
    def __init__(
        self,
        settings: Settings,
        amap: AmapPoiPort,
        osm: OsmEnvironmentPort,
        mock: MockMapDataPort,
    ) -> None:
        self.settings = settings
        self.amap = amap
        self.osm = osm
        self.mock = mock

    def fetch_water_risk_pois(self, keyword: str, bbox_gcj02: tuple[float, float, float, float], *, max_pages: int = 1) -> UnifiedDataset:
        """高德水体风险近似兜底 POI 查询（供水系不完整时由工作流调用；不直连具体 Provider）。"""
        return self.amap.fetch_pois(keyword, bbox_gcj02, dataset_type="WATER_RISK_POI", max_pages=max_pages)

    @staticmethod
    def _merge_poi_datasets(
        datasets: list[UnifiedDataset],
        *,
        dataset_type: str,
        features: list[dict[str, Any]] | None = None,
        force_degraded: bool = False,
    ) -> UnifiedDataset:
        """合并多关键词/多页 POI 数据集并保留最差来源质量，避免首个来源 GOOD 掩盖后续截断/降级。"""
        if not datasets:
            raise ValueError("datasets must not be empty")
        first = datasets[0]
        merged_features = list(features) if features is not None else [feature for ds in datasets for feature in ((ds.geojson or {}).get("features", []) or [])]
        warnings: list[str] = []
        for ds in datasets:
            for warning in ds.warnings:
                if warning not in warnings:
                    warnings.append(warning)
        degraded = force_degraded or any(ds.quality_status != "GOOD" or bool(ds.warnings) for ds in datasets)
        truncated_any = any(bool((ds.meta or {}).get("truncated")) for ds in datasets)
        quality = "DEGRADED" if (degraded or truncated_any) else first.quality_status
        meta = {
            **dict(first.meta),
            "sourceDatasetIds": [ds.dataset_id for ds in datasets],
            "sourceQualities": [ds.quality_status for ds in datasets],
            "sourceFeatureCounts": [ds.feature_count for ds in datasets],
            "truncatedAny": truncated_any,
        }
        return first.model_copy(
            update={
                "dataset_type": dataset_type,
                "geojson": {"type": "FeatureCollection", "features": merged_features},
                "feature_count": len(merged_features),
                "warnings": warnings,
                "quality_status": quality,
                "meta": meta,
            }
        )

    def acquire(self, region: RegionRecord, requested_mode: DataMode, strategy: Any) -> AcquisitionOutcome:
        if requested_mode == DataMode.MOCK:
            return self._acquire_mock(region, requested_mode=DataMode.MOCK)
        # REAL：只尝试真实数据；失败直接抛错（绝不静默改用 MOCK）
        return self._acquire_real(region, requested_mode=requested_mode, strategy=strategy)

    # ------------------------------------------------------------------ MOCK
    def _acquire_mock(self, region: RegionRecord, *, requested_mode: DataMode) -> AcquisitionOutcome:
        started = time.perf_counter()
        from app.spatial.geometry.validator import shape_from_geojson

        geom = shape_from_geojson(region.geometry)
        t0 = time.perf_counter()
        pharmacies = self.mock.fetch_pharmacies(geom)
        t1 = time.perf_counter()
        anchors = self.mock.fetch_demand_anchors(geom)
        t2 = time.perf_counter()
        env = self.mock.fetch_environment(geom)
        t3 = time.perf_counter()
        datasets: dict[str, UnifiedDataset] = {
            "pharmacies": pharmacies,
            "demand_anchors": anchors,
            "roads": env["roads"],
            "waterways": env["waterways"],
            "bridges": env["bridges"],
        }
        warnings = ["当前使用显式模拟数据（MOCK）：所有空间数据均为程序生成，仅用于演示，不代表任何真实地理事实或真实人口分布"]
        return AcquisitionOutcome(
            requested_mode=requested_mode,
            effective_mode=DataMode.MOCK,
            datasets=datasets,
            network_stats=None,
            network_diagnostics_reason="MOCK 模式不执行真实路网连通性诊断",
            warnings=warnings,
            timings={
                "pharmaciesMs": round((t1 - t0) * 1000, 2),
                "demandAnchorsMs": round((t2 - t1) * 1000, 2),
                "environmentMs": round((t3 - t2) * 1000, 2),
                "totalMs": round((time.perf_counter() - started) * 1000, 2),
            },
        )

    # ------------------------------------------------------------------ REAL
    def _acquire_real(self, region: RegionRecord, *, requested_mode: DataMode, strategy: Any) -> AcquisitionOutcome:
        timings: dict[str, float] = {}
        total_started = time.perf_counter()
        warnings: list[str] = []
        bbox = tuple(region.bbox)
        if len(bbox) != 4:
            raise AppError("INVALID_GEOMETRY", "区域缺少合法 bbox，无法获取外部数据", status_code=400)
        bbox_gcj = bbox_wgs84_to_gcj02(bbox)  # type: ignore[arg-type]

        # 1) 药店 POI（核心数据，失败即失败，不静默降级）
        config = strategy.config
        keywords_list = config.get("facilityPoiKeywords") or ["药店"]
        t0 = time.perf_counter()
        pharmacy_datasets: list[UnifiedDataset] = []
        for keyword in keywords_list:
            ds = self.amap.fetch_pois(
                keyword,
                bbox_gcj,
                dataset_type="PHARMACY_POI",
                max_pages=self.settings.amap_poi_max_pages,
            )
            if ds.feature_count > 0:
                pharmacy_datasets.append(ds)
        timings["pharmaciesMs"] = round((time.perf_counter() - t0) * 1000, 2)
        if not pharmacy_datasets:
            raise AppError(
                "DATA_INSUFFICIENT",
                f"高德 POI 检索未返回区域内{strategy.facilityLabel}数据，无法进行覆盖分析；未使用模拟数据替代",
                {"keywords": keywords_list, "provider": "AMAP"},
                status_code=422,
            )
        if len(pharmacy_datasets) > 1:
            pharmacies = self._merge_poi_datasets(pharmacy_datasets, dataset_type="PHARMACY_POI")
        else:
            pharmacies = pharmacy_datasets[0]
        if pharmacies.feature_count < 3:
            warnings.append(f"区域内仅检索到 {pharmacies.feature_count} 家{strategy.facilityLabel}，样本量偏少，覆盖结论代表性有限")
            if pharmacies.quality_status == "GOOD":
                pharmacies.quality_status = "DEGRADED"

        datasets: dict[str, UnifiedDataset] = {"pharmacies": pharmacies}

        # 2) 需求锚点 POI（辅助数据；失败时降级为均匀网格并披露，不切换 MOCK）
        anchor_keywords = strategy.internal.get("demandAnchorKeywords") or []
        if anchor_keywords:
            t0 = time.perf_counter()
            anchor_datasets: list[UnifiedDataset] = []
            anchor_failures = 0
            for keyword in anchor_keywords:
                try:
                    ds = self.amap.fetch_pois(
                        str(keyword),
                        bbox_gcj,
                        dataset_type="DEMAND_ANCHOR_POI",
                        max_pages=self.settings.amap_demand_poi_max_pages,
                    )
                    if ds.feature_count > 0:
                        anchor_datasets.append(ds)
                    else:
                        warnings.append(f"需求锚点 POI（{keyword}）检索为空")
                except AppError as exc:
                    anchor_failures += 1
                    warnings.append(f"需求锚点 POI（{keyword}）获取失败（{exc.code}: {exc.message}）")
            if anchor_datasets:
                # 阶段 22：多关键词真实 AMap 居住类 POI 合并（住宅小区/住宅区/公寓等），按名称+坐标去重
                merged_features: list[dict[str, Any]] = []
                seen_anchors: set[tuple[str, float, float]] = set()
                for ds in anchor_datasets:
                    for feature in (ds.geojson or {}).get("features", []):
                        props = (feature or {}).get("properties") or {}
                        geom = (feature or {}).get("geometry") or {}
                        coords = geom.get("coordinates") or []
                        try:
                            key = (str(props.get("name") or ""), round(float(coords[0]), 6), round(float(coords[1]), 6))
                        except (TypeError, ValueError, IndexError):
                            continue
                        if key in seen_anchors:
                            continue
                        seen_anchors.add(key)
                        merged_features.append(feature)
                anchors = self._merge_poi_datasets(
                    anchor_datasets,
                    dataset_type="DEMAND_ANCHOR_POI",
                    features=merged_features,
                    force_degraded=anchor_failures > 0,
                )
                if anchor_failures:
                    anchors.warnings = [*anchors.warnings, f"需求锚点 POI 有 {anchor_failures} 个关键词获取失败，需求代理完整性下降"]
                datasets["demand_anchors"] = anchors
            else:
                warnings.append("需求锚点 POI（" + "、".join(str(k) for k in anchor_keywords) + "）均未获取到：需求代理退化为均匀网格，不代表真实人口分布")
            timings["demandAnchorsMs"] = round((time.perf_counter() - t0) * 1000, 2)

        # 3) OSM 环境数据（核心环境图层；REAL 失败即显式失败）
        if not self.settings.osm_enabled:
            raise AppError(
                "DATA_PROVIDER_ERROR",
                "OSM 数据源已禁用（OSM_ENABLED=false），REAL 模式无法获取道路与水系数据；可显式选择 MOCK 模式演示",
                {"provider": "OSM", "requestedDataMode": requested_mode.value},
                status_code=503,
            )
        t0 = time.perf_counter()
        env_bundle = self.osm.fetch_bundle(bbox)  # type: ignore[arg-type]
        timings["osmBundleMs"] = round((time.perf_counter() - t0) * 1000, 2)
        roads = env_bundle["roads"]
        roads_missing = roads.feature_count == 0
        if roads_missing:
            # 道路是环境感知/道路可达性辅助维度；实时 OSM 未返回时保留 REAL POI 主流程并显式披露退化。
            road_provenance = provenance_from_meta(roads.meta, default_source="OSM")
            warnings.append(
                f"OSM 实时数据源在分析区域内未返回道路数据（method={road_provenance.get('retrievalMethod') or 'UNKNOWN'}，"
                f"status={road_provenance.get('retrievalStatus') or 'UNKNOWN'}，"
                f"reason={road_provenance.get('degradationReason') or '未返回可用道路'}）；"
                "本次跳过道路密度、路网连通性诊断与道路可达性评分维度，覆盖与候选评分仅使用药店 POI、需求代理与欧氏距离；未使用模拟数据替代"
            )
        else:
            datasets["roads"] = roads
        datasets["waterways"] = env_bundle["waterways"]
        datasets["bridges"] = env_bundle["bridges"]
        walking_barriers = env_bundle.get("barriers")
        if walking_barriers is not None and walking_barriers.feature_count > 0:
            datasets["walking_barriers"] = walking_barriers

        # 4) 路网连通性诊断（条件能力；失败仅披露，不阻断欧氏覆盖主流程）
        network_stats: dict[str, Any] | None = None
        network_reason: str | None = None
        if self.settings.network_diagnostics_enabled and not roads_missing:
            t0 = time.perf_counter()
            try:
                network_stats = self.osm.fetch_walking_network_stats(bbox)  # type: ignore[arg-type]
            except Exception as exc:  # noqa: BLE001
                network_stats = {"available": False, "status": "ERROR", "warnings": [f"路网连通性诊断异常：{exc}"]}
                network_reason = "OSM 路网诊断异常"
            timings["networkDiagnosticsMs"] = round((time.perf_counter() - t0) * 1000, 2)
            if network_stats is not None and not network_stats.get("available"):
                network_reason = "; ".join(network_stats.get("warnings", [])) or "数据不足"
        elif roads_missing:
            network_reason = "道路数据缺失，未执行路网连通性诊断"
        else:
            network_reason = "网络连通性诊断已通过配置关闭（NETWORK_DIAGNOSTICS_ENABLED=false）"

        timings["totalMs"] = round((time.perf_counter() - total_started) * 1000, 2)
        return AcquisitionOutcome(
            requested_mode=requested_mode,
            effective_mode=DataMode.REAL,
            datasets=datasets,
            network_stats=network_stats,
            network_diagnostics_reason=network_reason,
            warnings=warnings,
            timings=timings,
        )
