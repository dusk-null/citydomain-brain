"""地图数据获取用例：统一管理 AMap / OSM / MOCK 与 REAL / MOCK 数据模式。

数据模式语义（01/02 号文档）：
- REAL：只使用真实数据；所需数据获取失败即失败，绝不静默切换 MOCK。
- MOCK：显式使用模拟数据，事件/日志/结果元数据全链路标识 MOCK。
（AUTO / 优先真实 模式及自动降级逻辑已移除：REAL 失败显式失败，不会静默改用 MOCK。）
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any

from app.application.ports import AmapPoiPort, ElevationSamplingPort, MockMapDataPort, OsmEnvironmentPort
from app.core.config import Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset
from app.domain.enums import DataMode
from app.domain.events import utc_now_iso
from app.domain.provenance import provenance_from_meta
from app.domain.region import RegionRecord
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84, wgs84_to_gcj02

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


def _haversine_meters(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    """两点 WGS84 球面近似距离（米）。"""
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * radius * math.asin(min(1.0, math.sqrt(a)))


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
        elevation: ElevationSamplingPort | None = None,
    ) -> None:
        self.settings = settings
        self.amap = amap
        self.osm = osm
        self.mock = mock
        self.elevation = elevation

    def walking_elevation_sampler(self) -> Any | None:
        """按配置返回 DEM 批量采样函数；未启用/未注入高程提供方时返回 None（按标签/平地处理并披露）。"""
        if not bool(getattr(self.settings, "walking_dem_enabled", False)) or self.elevation is None:
            return None
        return self.elevation.sample_many

    def fetch_water_risk_pois(self, keyword: str, bbox_gcj02: tuple[float, float, float, float], *, max_pages: int = 1) -> UnifiedDataset:
        """高德水体风险近似兜底 POI 查询（供水系不完整时由工作流调用；不直连具体 Provider）。"""
        return self.amap.fetch_pois(keyword, bbox_gcj02, dataset_type="WATER_RISK_POI", max_pages=max_pages)

    def diagnose_nearby_pharmacies(
        self,
        center_wgs84: tuple[float, float],
        *,
        search_radius_m: float = 3000.0,
        keywords: tuple[str, ...] = ("药店", "药房"),
        max_results: int = 5,
        facility_label: str = "药店",
    ) -> dict[str, Any]:
        """通用周边设施诊断：按中心点周边矩形检索真实设施（默认药店），按直线距离返回最近结果与建议扩大半径。

        只读诊断，不创建任务、不修改区域；结果为高德 GCJ02 转 WGS84 后的近似直线距离，
        不代表步行距离或实际可达性。失败/无数据显式返回 available=false + warnings。
        关键词与设施名称由行业策略配置传入（其他行业可复用同一诊断逻辑）。
        """
        label = (facility_label or "药店").strip() or "药店"
        try:
            lng, lat = float(center_wgs84[0]), float(center_wgs84[1])
        except (TypeError, ValueError, IndexError):
            return {"available": False, "nearest": None, "nearestPharmacies": [], "warnings": ["中心点坐标非法"]}
        if not (-180 <= lng <= 180 and -90 <= lat <= 90):
            return {"available": False, "nearest": None, "nearestPharmacies": [], "warnings": ["中心点坐标超出范围"]}
        radius = max(500.0, min(float(search_radius_m or 3000.0), 10000.0))
        lat_delta = radius / 111_320.0
        lng_delta = radius / (111_320.0 * max(0.1, math.cos(math.radians(lat))))
        bbox_wgs = (lng - lng_delta, lat - lat_delta, lng + lng_delta, lat + lat_delta)
        bbox_gcj = bbox_wgs84_to_gcj02(bbox_wgs)
        warnings: list[str] = []
        found: dict[tuple[str, int, int], dict[str, Any]] = {}
        any_request_ok = False
        for keyword in keywords:
            try:
                ds = self.amap.fetch_pois(keyword, bbox_gcj, dataset_type="PHARMACY_DIAGNOSTIC_POI", max_pages=1)
                any_request_ok = True
            except Exception as exc:  # noqa: BLE001 - 诊断失败不能抛给对话主流程
                warnings.append(f"周边{label}检索（{keyword}）失败：{type(exc).__name__}: {str(exc)[:120]}")
                continue
            for feature in (ds.geojson or {}).get("features", []):
                geom = (feature or {}).get("geometry") or {}
                coords = geom.get("coordinates") or []
                props = (feature or {}).get("properties") or {}
                try:
                    g_lng, g_lat = float(coords[0]), float(coords[1])
                except (TypeError, ValueError, IndexError):
                    continue
                w_lng, w_lat = gcj02_to_wgs84(g_lng, g_lat)
                distance = _haversine_meters(lng, lat, w_lng, w_lat)
                if not math.isfinite(distance) or distance > radius:
                    continue
                name = str(props.get("name") or "").strip() or f"未命名{label}"
                key = (name, int(round(w_lng * 10_000)), int(round(w_lat * 10_000)))
                record = {
                    "name": name,
                    "address": str(props.get("address") or "").strip() or None,
                    "longitude": round(w_lng, 6),
                    "latitude": round(w_lat, 6),
                    "distanceMeters": round(distance, 1),
                }
                existing = found.get(key)
                if existing is None or record["distanceMeters"] < existing["distanceMeters"]:
                    found[key] = record
        nearest = sorted(found.values(), key=lambda item: item["distanceMeters"])
        nearest = nearest[: max(1, int(max_results))]
        nearest_one = nearest[0] if nearest else None
        suggested_radius = None
        if nearest_one is not None:
            # 最近药店距离向上取整到 100 m 再加 100 m 余量，至少 500 m，最多 10000 m
            suggested_radius = int(min(10000, max(500, math.ceil(nearest_one["distanceMeters"] / 100.0) * 100 + 100)))
        if not any_request_ok and warnings:
            warnings.append(f"周边{label}诊断不可用（高德 Key/网络/配额问题）；不得据此编造最近{label}或建议距离")
        elif not nearest and not warnings:
            warnings.append(f"周边 {int(radius)} m 内未检索到{label}")
        return {
            "available": any_request_ok,
            "centerWgs84": [round(lng, 6), round(lat, 6)],
            "searchedRadiusMeters": round(radius, 1),
            "nearest": nearest_one,
            "nearestPharmacies": nearest,
            "suggestedRadiusMeters": suggested_radius,
            "dataSource": "AMAP_POI_DIAGNOSTIC",
            "distanceType": "STRAIGHT_LINE_APPROXIMATE",
            "warnings": warnings,
            "note": f"周边{label}为高德 POI 矩形检索后按 WGS84 直线距离排序，不是步行距离或真实可达性；建议半径仅作重新分析参考，需用户确认后再创建任务。",
        }

    def fetch_realtime_traffic(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, Any]:
        """高德交通态势 -> WGS84 归一化快照（车行路况代理）。

        任何失败都返回 available=False 的快照并写入 warnings，由上层显式披露、绝不阻断主流程；
        返回折线坐标已由 GCJ-02 转为 WGS84，与 OSM 步行网络同坐标口径。
        """
        snapshot: dict[str, Any] = {
            "provider": "AMAP",
            "dataMode": "REALTIME_TRAFFIC",
            "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
            "available": False,
            "status": "UNAVAILABLE",
            "coordinateSystem": "WGS84",
            "observedAt": utc_now_iso(),
            "bbox": [float(v) for v in bbox_wgs84],
            "description": None,
            "evaluation": {},
            "roadCount": 0,
            "segmentCount": 0,
            "roads": [],
            "warnings": [],
            "note": "高德交通态势为机动车路况（畅通/缓行/拥堵/严重拥堵），映射到步行边仅作拥挤代理，不代表步行人流或人行道实测",
        }
        fetcher = getattr(self.amap, "fetch_traffic_snapshot", None)
        if not callable(fetcher):
            snapshot["warnings"] = ["高德客户端不支持交通态势查询，未接入实时路况"]
            return snapshot
        try:
            raw = fetcher(bbox_wgs84_to_gcj02(tuple(float(v) for v in bbox_wgs84)))  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - 路况为可选增强，失败只披露不阻断
            logger.warning("高德交通态势获取失败：%s: %s", type(exc).__name__, exc)
            snapshot["warnings"] = [f"高德交通态势获取失败（{type(exc).__name__}: {exc}），未接入实时路况"]
            return snapshot
        if not isinstance(raw, dict):
            snapshot["warnings"] = ["高德交通态势返回结构异常，未接入实时路况"]
            return snapshot
        roads: list[dict[str, Any]] = []
        for road in raw.get("roads") or []:
            if not isinstance(road, dict):
                continue
            points: list[list[float]] = []
            for point in road.get("polyline") or []:
                try:
                    lng, lat = gcj02_to_wgs84(float(point[0]), float(point[1]))
                except (TypeError, ValueError, IndexError):
                    continue
                points.append([round(float(lng), 7), round(float(lat), 7)])
            if len(points) < 2:
                continue
            roads.append({**road, "polyline": points})
        snapshot.update(
            {
                "available": bool(roads),
                "status": str(raw.get("status") or ("AVAILABLE" if roads else "NO_DATA")),
                "observedAt": raw.get("observedAt") or snapshot["observedAt"],
                "description": raw.get("description"),
                "evaluation": raw.get("evaluation") if isinstance(raw.get("evaluation"), dict) else {},
                "roadCount": int(raw.get("roadCount") or 0),
                "segmentCount": len(roads),
                "roads": roads,
                "warnings": [str(item) for item in (raw.get("warnings") or [])],
            }
        )
        return snapshot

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

    def acquire(
        self,
        region: RegionRecord,
        requested_mode: DataMode,
        strategy: Any,
        *,
        prefer_poi_source: str | None = None,
    ) -> AcquisitionOutcome:
        """采集区域数据。``prefer_poi_source`` 为任务编排器指定的数据源偏好（AUTO/AMAP/OSM，默认 AUTO）。"""
        if requested_mode == DataMode.MOCK:
            return self._acquire_mock(region, requested_mode=DataMode.MOCK, strategy=strategy)
        # REAL：只尝试真实数据；失败直接抛错（绝不静默改用 MOCK）
        return self._acquire_real(region, requested_mode=requested_mode, strategy=strategy, prefer_poi_source=prefer_poi_source)

    # ------------------------------------------------------------------ MOCK
    def _acquire_mock(self, region: RegionRecord, *, requested_mode: DataMode, strategy: Any = None) -> AcquisitionOutcome:
        started = time.perf_counter()
        from app.spatial.geometry.validator import shape_from_geojson

        geom = shape_from_geojson(region.geometry)
        t0 = time.perf_counter()
        facility_label = str(getattr(strategy, "facilityLabel", "") or "药店") if strategy is not None else "药店"
        try:
            pharmacies = self.mock.fetch_pharmacies(geom, facility_label=facility_label)
        except TypeError:
            # 兼容未接受 facility_label 的旧 Mock 端口实现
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
    def _acquire_real(
        self,
        region: RegionRecord,
        *,
        requested_mode: DataMode,
        strategy: Any,
        prefer_poi_source: str | None = None,
    ) -> AcquisitionOutcome:
        timings: dict[str, float] = {}
        total_started = time.perf_counter()
        warnings: list[str] = []
        bbox = tuple(region.bbox)
        if len(bbox) != 4:
            raise AppError("INVALID_GEOMETRY", "区域缺少合法 bbox，无法获取外部数据", status_code=400)
        bbox_gcj = bbox_wgs84_to_gcj02(bbox)  # type: ignore[arg-type]

        # 1) 药店 POI（核心数据；高德无结果/失败时动态切换到 OSM Overpass 备用真实源，仍无结果则失败并给出可行动诊断）
        config = strategy.config
        keywords_list = config.get("facilityPoiKeywords") or ["药店"]
        t0 = time.perf_counter()
        pharmacy_datasets: list[UnifiedDataset] = []
        empty_primary_dataset: UnifiedDataset | None = None
        poi_failures: list[str] = []
        first_provider_error: AppError | None = None
        poi_request_ok = False
        preference = str(prefer_poi_source or "AUTO").strip().upper()
        if preference not in {"AUTO", "AMAP", "OSM"}:
            preference = "AUTO"
        skipped_amap = preference == "OSM"
        if skipped_amap:
            poi_failures.append("按任务编排决策跳过 AMAP，直接使用 OSM 备用真实源")
        for keyword in ([] if skipped_amap else keywords_list):
            try:
                ds = self.amap.fetch_pois(
                    keyword,
                    bbox_gcj,
                    dataset_type="PHARMACY_POI",
                    max_pages=self.settings.amap_poi_max_pages,
                )
            except Exception as exc:  # noqa: BLE001 - 记录后区分“数据源故障”与“区域内确无结果”
                if isinstance(exc, AppError) and first_provider_error is None:
                    first_provider_error = exc
                logger.warning("高德 POI 检索失败 keyword=%s：%s: %s", keyword, type(exc).__name__, exc)
                poi_failures.append(f"{keyword}: {type(exc).__name__}: {str(exc)[:120]}")
                continue
            poi_request_ok = True
            if ds.feature_count > 0:
                pharmacy_datasets.append(ds)
            elif empty_primary_dataset is None:
                # A successful Provider response with zero in-region features is a real
                # observation (“no existing facilities”), not a provider failure. Keep it
                # so site-selection tasks can use a valid zero baseline instead of failing.
                empty_primary_dataset = ds
        timings["pharmaciesMs"] = round((time.perf_counter() - t0) * 1000, 2)
        data_source_switch: dict[str, Any] | None = None
        fallback_warnings: list[str] = []
        if not pharmacy_datasets:
            if not poi_request_ok and first_provider_error is not None:
                # 高德数据源自身故障/未配置（并非区域内无药店）：保持原始 provider 错误，不伪装成数据缺口
                raise first_provider_error
            secondary = None
            if preference != "AMAP":
                secondary, data_source_switch, fallback_warnings = self._try_secondary_facility_source(
                    bbox,
                    strategy=strategy,
                    primary_reason=("；".join(poi_failures) if poi_failures else "高德 POI 在分析区域内无结果"),
                    skip_primary=skipped_amap,
                )
                warnings.extend(fallback_warnings)
            else:
                warnings.append("任务编排决策限定仅使用高德 POI（AMAP_ONLY），未尝试 OSM 备用真实源")
            if secondary is not None and secondary.feature_count > 0:
                pharmacy_datasets.append(secondary)
                timings["pharmaciesFallbackMs"] = round((time.perf_counter() - t0) * 1000, 2)
            elif secondary is not None and empty_primary_dataset is None:
                # OSM/Overpass also answered successfully with zero facilities.
                empty_primary_dataset = secondary
            elif empty_primary_dataset is None:
                from app.application.actionable_diagnostics import diagnose_missing_facilities, missing_facility_failure_details

                diagnosis = diagnose_missing_facilities(
                    self,
                    region,
                    facility_label=strategy.facilityLabel,
                    keywords=tuple(strategy.diagnostic_keywords),
                )
                actionable = diagnosis["actionable"]
                if skipped_amap:
                    lead = f"按编排决策使用 OSM 备用真实源检索仍未返回区域内{strategy.facilityLabel}数据，无法进行覆盖分析；未使用模拟数据替代"
                elif preference == "AMAP":
                    lead = f"高德 POI 检索未返回区域内{strategy.facilityLabel}数据（仅使用高德源，未切换备用源），无法进行覆盖分析；未使用模拟数据替代"
                else:
                    lead = f"高德 POI 检索未返回区域内{strategy.facilityLabel}数据，无法进行覆盖分析；未使用模拟数据替代"
                message = lead + diagnosis["messageSuffix"]
                details = missing_facility_failure_details(
                    actionable,
                    {
                        "keywords": keywords_list,
                        "provider": "OSM_OVERPASS" if skipped_amap else "AMAP",
                        "sourcePreference": preference,
                        "secondarySourceTried": bool(fallback_warnings),
                        "secondarySourceWarnings": list(fallback_warnings),
                        "amapFailures": poi_failures,
                    },
                )
                raise AppError("DATA_INSUFFICIENT", message, details, status_code=422)
        if len(pharmacy_datasets) > 1:
            pharmacies = self._merge_poi_datasets(pharmacy_datasets, dataset_type="PHARMACY_POI")
        elif pharmacy_datasets:
            pharmacies = pharmacy_datasets[0]
        else:
            assert empty_primary_dataset is not None
            pharmacies = empty_primary_dataset
        if pharmacies.feature_count == 0:
            warnings.append(
                f"真实数据源在分析区域内未检索到任何既有{strategy.facilityLabel}：以 0 家现状基线继续，"
                "可基于需求代理与候选点做新增选址推荐；未使用模拟数据替代"
            )
        elif pharmacies.feature_count < 3:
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
        walking_crossings = env_bundle.get("crossings")
        if walking_crossings is not None and walking_crossings.feature_count > 0:
            datasets["walking_crossings"] = walking_crossings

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
            fallback=data_source_switch,
            timings=timings,
        )

    def _try_secondary_facility_source(
        self,
        bbox: tuple[float, float, float, float],
        *,
        strategy: Any,
        primary_reason: str,
        skip_primary: bool = False,
    ) -> tuple[UnifiedDataset | None, dict[str, Any] | None, list[str]]:
        """主数据源（高德 POI）无结果/失败时，按行业配置尝试 OSM Overpass 备用真实设施数据。

        备用标签由行业配置 ``osmFallback``（如 {"key":"amenity","value":"pharmacy"}）决定；
        只切换真实数据源并显式披露 source switch；不切换 MOCK、不修改区域边界。
        未配置备用源 / 不可用 / 无结果时返回 (None, None, warnings)，由调用方继续抛出可行动失败。
        """
        warnings_out: list[str] = []
        label = str(getattr(strategy, "facilityLabel", "") or "设施")
        osm_fallback = getattr(strategy, "osm_fallback", None)
        if not isinstance(osm_fallback, dict) or not osm_fallback.get("key") or not osm_fallback.get("value"):
            warnings_out.append(f"当前行业（{label}）未配置 OSM 备用数据源，跳过备用源检索")
            return None, None, warnings_out
        fetch_generic = getattr(self.osm, "fetch_facilities", None)
        fetch_legacy = getattr(self.osm, "fetch_pharmacies", None)
        if not callable(fetch_generic) and not callable(fetch_legacy):
            return None, None, warnings_out
        if not bool(getattr(self.settings, "osm_enabled", False)):
            warnings_out.append("OSM 数据源已禁用，未尝试备用源检索")
            return None, None, warnings_out
        # 注意：不依赖 OSM API 0.6 的 online 开关；Overpass 查询自身失败会在此被捕获并披露。
        dataset_type = str(osm_fallback.get("datasetType") or "PHARMACY_POI")
        try:
            if callable(fetch_generic):
                dataset = fetch_generic(
                    bbox,
                    osm_key=str(osm_fallback["key"]),
                    osm_value=str(osm_fallback["value"]),
                    dataset_type=dataset_type,
                    facility_label=label,
                )
            else:
                dataset = fetch_legacy(bbox)
        except Exception as exc:  # noqa: BLE001 - 备用源失败不遮蔽主失败，只披露
            logger.warning("OSM 备用设施源拉取失败 bbox=%s：%s: %s", bbox, type(exc).__name__, exc)
            warnings_out.append(f"OSM 备用设施源拉取失败（{type(exc).__name__}：{str(exc)[:120]}）")
            return None, None, warnings_out
        if dataset is None:
            warnings_out.append(f"OSM 备用设施源未返回分析区域内{label}数据（真实数据源均为空）")
            return None, None, warnings_out
        if dataset.feature_count <= 0:
            warnings_out.append(f"OSM 备用设施源也未返回分析区域内{label}（真实数据源均为空）")
            # Return the real empty dataset to the caller: zero existing facilities is a
            # valid zero-baseline observation for site selection, not DATA_INSUFFICIENT.
            return dataset, None, warnings_out
        provider = str((dataset.meta or {}).get("retrievalMethod") or dataset.provider or "OSM_OVERPASS")
        if skip_primary:
            switch = {
                "kind": "DATA_SOURCE_SWITCH",
                "dataset": "pharmacies",
                "facilityLabel": label,
                "from": "AMAP_POI_SKIPPED_BY_ORCHESTRATOR",
                "to": provider,
                "reason": primary_reason,
                "featureCount": int(dataset.feature_count),
                "semantics": f"任务编排器决定跳过高德 POI，直接使用 {provider} 备用真实数据源；未降级为模拟数据",
                "warning": (
                    f"任务编排器决定跳过 AMAP，直接使用 {provider} 备用真实数据源（{primary_reason}）；"
                    "仍为真实数据、未使用模拟替代；样本完整性与高德口径可能不同"
                ),
            }
        else:
            switch = {
                "kind": "DATA_SOURCE_SWITCH",
                "dataset": "pharmacies",
                "facilityLabel": label,
                "from": "AMAP_POI",
                "to": provider,
                "reason": primary_reason,
                "featureCount": int(dataset.feature_count),
                "semantics": f"高德 POI 在主区域无结果/失败后，动态切换到 {provider} 实时真实数据；未降级为模拟数据",
                "warning": (
                    f"高德 POI 未返回区域内{label}数据（{primary_reason}），"
                    f"已动态切换到 {provider} 备用真实数据源，仍为真实数据、未使用模拟替代；样本完整性与高德口径可能不同"
                ),
            }
        warnings_out.append(str(switch["warning"]))
        return dataset, switch, warnings_out
