"""分析工具应用服务（阶段 8）：为白名单 GIS/数据/解释 Skills 提供无状态/有缓存的 Application 入口。

仅编排既有 Application/Domain 服务与算法，不实现新 GIS 算法：
- locate_region → RegionService.get_region（仅返回视图定位元数据）
- fetch_layer → MapDataService.acquire（按 region+mode+applicationType 缓存本次采集结果，供多个 data.fetch_* 工具复用）
- normalize_datasets → SpatialNormalizer.normalize_all
- detect_environment → app.spatial.environment.analyzer.analyze_environment
- compose_explanation → ExplanationGenerator.polish（只做语言组织，数字回查仍在生成器内）

任务执行图未改为调用这些工具（仍由既有 17 节点 TaskExecutor 运行）；本模块供 SkillRegistry 白名单工具独立调用/测试。
缓存为单 Worker 内存 LRU + TTL（按 acquisition_cache_ttl_seconds / acquisition_cache_max_entries），重启清空，避免长期陈旧与无界增长。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from app.application.map_data_service import AcquisitionOutcome, MapDataService
from app.application.ports import ExplanationPort
from app.application.region_service import RegionService
from app.application.spatial_normalizer import SpatialNormalizer
from app.applications.registry import ApplicationRegistry
from app.core.config import Settings
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset
from app.domain.enums import DataMode
from app.spatial.candidates.generator import generate_candidates as _generate_candidates
from app.spatial.coverage.euclidean import analyze_euclidean_coverage
from app.spatial.demand.proxy import generate_demand_grid
from app.spatial.environment.analyzer import analyze_environment
from app.spatial.geometry.validator import shape_from_geojson

VALID_DATA_LAYERS = ("pharmacies", "roads", "waterways")


class _AcquisitionCache:
    """有界 TTL-LRU 缓存：避免长驻进程内存无界增长与过期采集结果长期复用。"""

    def __init__(self, *, ttl_seconds: float, max_entries: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._clock = clock
        self._entries: OrderedDict[tuple[str, str, str], tuple[float, AcquisitionOutcome]] = OrderedDict()
        self._lock = threading.RLock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def get(self, key: tuple[str, str, str]) -> AcquisitionOutcome | None:
        if self.ttl_seconds <= 0:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, outcome = entry
            if self._clock() - stored_at > self.ttl_seconds:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return outcome

    def put_if_absent(self, key: tuple[str, str, str], outcome: AcquisitionOutcome) -> AcquisitionOutcome:
        """并发未命中时保留先写入的结果（与旧 setdefault 语义一致）。"""
        if self.ttl_seconds <= 0:
            return outcome
        with self._lock:
            entry = self._entries.get(key)
            now = self._clock()
            if entry is not None and now - entry[0] <= self.ttl_seconds:
                self._entries.move_to_end(key)
                return entry[1]
            self._entries[key] = (now, outcome)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
            return outcome


def _dataset_points(dataset: UnifiedDataset | None) -> list[tuple[float, float]]:
    if dataset is None:
        return []
    points: list[tuple[float, float]] = []
    for feature in (dataset.geojson or {}).get("features", []):
        geom = feature.get("geometry") or {}
        coords = geom.get("coordinates") or []
        if geom.get("type") == "Point" and len(coords) >= 2:
            points.append((float(coords[0]), float(coords[1])))
    return points


def _union_metric(dataset: UnifiedDataset | None, epsg: int) -> Any:
    """与任务图同口径：将线/面数据投影到区域米制 CRS 后取并集（用于候选硬约束/道路评分）。"""
    if dataset is None or not dataset.geojson:
        return None
    from shapely.geometry import shape
    from shapely.ops import unary_union

    from app.spatial.coordinate.projection import project_to_metric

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


class AnalysisToolbox:
    def __init__(
        self,
        *,
        settings: Settings,
        region_service: RegionService,
        map_data: MapDataService,
        applications: ApplicationRegistry,
        normalizer: SpatialNormalizer,
        explainer: ExplanationPort,
    ) -> None:
        self.settings = settings
        self.region_service = region_service
        self.map_data = map_data
        self.applications = applications
        self.normalizer = normalizer
        self.explainer = explainer
        self._acquisition_cache = _AcquisitionCache(
            ttl_seconds=float(getattr(settings, "acquisition_cache_ttl_seconds", 900.0)),
            max_entries=int(getattr(settings, "acquisition_cache_max_entries", 16)),
        )

    # ------------------------------------------------------------ map.locate_region
    def locate_region(self, region_id: str) -> dict[str, Any]:
        region = self.region_service.get_region(region_id)
        if not region.centroid or not region.bbox:
            raise AppError(
                "REGION_VIEWPORT_UNAVAILABLE",
                "该区域缺少 centroid/bbox，无法给出地图定位参数",
                {"regionId": region.regionId},
                status_code=422,
            )
        return {
            "regionId": region.regionId,
            "name": region.name,
            "center": [float(region.centroid[0]), float(region.centroid[1])],
            "bbox": [float(v) for v in region.bbox[:4]],
            "fit": True,
            "internalCoordinateSystem": region.coordinateSystem,
            "displayCoordinateSystem": "GCJ02",
            "note": "内部 WGS84；前端/高德底图显示时按既有 WGS84→GCJ-02 纠偏逻辑展示；此工具只返回定位参数，不计算几何。",
        }

    # ------------------------------------------------------------ data.fetch_*
    def fetch_layer(
        self,
        region_id: str,
        layer: str,
        *,
        requested_data_mode: str | None = None,
        application_type: str | None = None,
    ) -> dict[str, Any]:
        if layer not in VALID_DATA_LAYERS:
            raise AppError("DATA_LAYER_UNSUPPORTED", f"未知数据层：{layer}（支持 {', '.join(VALID_DATA_LAYERS)}）", status_code=422)
        mode_text = (requested_data_mode or self.settings.data_mode or "REAL").upper()
        try:
            mode = DataMode(mode_text)
        except ValueError as exc:
            raise AppError("DATA_MODE_INVALID", f"不支持的 dataMode：{mode_text}", {"allowed": [m.value for m in DataMode]}, status_code=422) from exc
        resolved_type = (application_type or "").strip() or self.applications.default_type()
        try:
            strategy = self.applications.get(resolved_type)
        except Exception as exc:  # noqa: BLE001
            raise AppError("APPLICATION_UNSUPPORTED", f"不支持的行业：{resolved_type}", {"applicationType": resolved_type}, status_code=422) from exc
        region = self.region_service.get_region(region_id)
        key = (region.regionId, mode.value, strategy.applicationType)
        outcome = self._acquisition_cache.get(key)
        cache_used = outcome is not None
        if outcome is None:
            # 与任务执行图一致：REAL/AUTO/MOCK 的语义、披露、失败不静默降级均由 MapDataService.acquire 决定
            outcome = self.map_data.acquire(region, mode, strategy)
            outcome = self._acquisition_cache.put_if_absent(key, outcome)
        dataset = outcome.datasets.get(layer)
        if dataset is None:
            raise AppError(
                "DATA_LAYER_UNAVAILABLE",
                f"本次采集结果中没有 {layer} 数据层（effectiveDataMode={outcome.effective_mode.value}）",
                {"regionId": region.regionId, "layer": layer, "available": sorted(outcome.datasets)},
                status_code=422,
            )
        return {
            "layer": layer,
            "regionId": region.regionId,
            "applicationType": strategy.applicationType,
            "requestedDataMode": outcome.requested_mode.value,
            "effectiveDataMode": outcome.effective_mode.value,
            "dataset": dataset.model_dump(mode="json"),
            "warnings": list(outcome.warnings),
            "networkDiagnosticsReason": outcome.network_diagnostics_reason,
            "fallback": outcome.fallback,
            "timingsMs": float((outcome.timings or {}).get("totalMs") or 0.0),
            "cacheUsed": cache_used,
        }

    # ------------------------------------------------------------ spatial.normalize
    def normalize_datasets(self, region_id: str, datasets: dict[str, Any]) -> dict[str, Any]:
        if not datasets:
            raise AppError("NORMALIZE_INPUT_EMPTY", "datasets 不能为空", status_code=422)
        region = self.region_service.get_region(region_id)
        try:
            parsed = {key: UnifiedDataset.model_validate(value) for key, value in datasets.items()}
        except Exception as exc:  # noqa: BLE001
            raise AppError("NORMALIZE_INPUT_INVALID", f"datasets 无法解析为 UnifiedDataset：{type(exc).__name__}", status_code=422) from exc
        try:
            region_geom = shape_from_geojson(region.geometry)
        except Exception as exc:  # noqa: BLE001
            raise AppError("INVALID_GEOMETRY", "区域几何无法解析，无法裁剪/标准化", {"regionId": region_id}, status_code=422) from exc
        normalized = self.normalizer.normalize_all(parsed, region_geom)
        return {
            "regionId": region.regionId,
            "datasets": {key: value.model_dump(mode="json") for key, value in normalized.items()},
            "datasetKeys": list(normalized),
            "featureCounts": {key: value.feature_count for key, value in normalized.items()},
            "warnings": ["标准化使用与任务执行图相同的 SpatialNormalizer（坐标统一/区域裁剪/几何有效性处理）；不计算覆盖或候选。"]
        }

    # ------------------------------------------------------------ coverage.euclidean
    def coverage_euclidean(
        self,
        region_id: str,
        pharmacies_dataset: dict[str, Any],
        threshold_meters: float,
        *,
        buffer_resolution: int = 16,
        include_geometry: bool = False,
    ) -> dict[str, Any]:
        """既有设施 + 服务半径的欧氏面积覆盖（只调用 analyze_euclidean_coverage，不偷换为 MCLP/网络覆盖）。"""
        from app.spatial.coverage.euclidean import CoverageError

        region = self.region_service.get_region(region_id)
        try:
            dataset = UnifiedDataset.model_validate(pharmacies_dataset)
        except Exception as exc:  # noqa: BLE001
            raise AppError("COVERAGE_INPUT_INVALID", f"pharmaciesDataset 无法解析为 UnifiedDataset：{type(exc).__name__}", status_code=422) from exc
        facilities: list[tuple[float, float]] = []
        for feature in (dataset.geojson or {}).get("features", []):
            geom = feature.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if geom.get("type") == "Point" and len(coords) >= 2:
                facilities.append((float(coords[0]), float(coords[1])))
        try:
            epsg = int(str(region.metricCrs).split(":")[1])
            coverage = analyze_euclidean_coverage(
                shape_from_geojson(region.geometry),
                facilities,
                float(threshold_meters),
                epsg=epsg,
                buffer_resolution=max(1, int(buffer_resolution)),
            )
        except CoverageError as exc:
            raise AppError("COVERAGE_FAILED", str(exc), {"regionId": region_id}, status_code=422) from exc
        result = {
            "regionId": region.regionId,
            "thresholdMeters": float(threshold_meters),
            "facilityCount": len(facilities),
            "metricEpsg": coverage.metric_epsg,
            "metrics": coverage.metrics(),
            "note": "欧氏距离缓冲口径（非路网可达性/步行时间；非真实人口覆盖率）；仅现状设施覆盖，不包含候选点/MCLP/What-if。",
        }
        if include_geometry:
            # 供任务图 CoverageResult 重建（米制 CRS 的 Shapely geometry → GeoJSON）；独立工具默认不返回几何以保持轻量
            from shapely.geometry import mapping

            result.update(
                {
                    "coverageGeoJson": mapping(coverage.coverage_metric),
                    "uncoveredGeoJson": mapping(coverage.uncovered_metric),
                    "regionGeoJson": mapping(coverage.region_metric),
                    "bufferResolution": int(buffer_resolution),
                    "facilityBufferCount": int(coverage.facility_buffer_count),
                    "metricBounds": [float(v) for v in coverage.metric_bounds],
                }
            )
        return result

    # ------------------------------------------------------------ candidate.generate_and_score
    def generate_candidates(
        self,
        region_id: str,
        pharmacies_dataset: dict[str, Any],
        threshold_meters: float,
        new_facility_count: int,
        *,
        roads_dataset: dict[str, Any] | None = None,
        waterways_dataset: dict[str, Any] | None = None,
        demand_anchors_dataset: dict[str, Any] | None = None,
        application_type: str | None = None,
    ) -> dict[str, Any]:
        """单点评分候选生成（不运行 MCLP；k=0 仅分析现状时不生成候选）。调用既有 generate_demand_grid + generate_candidates。"""
        region = self.region_service.get_region(region_id)
        strategy = self.applications.get((application_type or "").strip() or self.applications.default_type())
        internal = strategy.internal
        try:
            parsed_pharmacies = UnifiedDataset.model_validate(pharmacies_dataset)
            parsed_roads = UnifiedDataset.model_validate(roads_dataset) if roads_dataset is not None else None
            parsed_water = UnifiedDataset.model_validate(waterways_dataset) if waterways_dataset is not None else None
            parsed_anchors = UnifiedDataset.model_validate(demand_anchors_dataset) if demand_anchors_dataset is not None else None
        except Exception as exc:  # noqa: BLE001
            raise AppError("CANDIDATE_INPUT_INVALID", f"数据集无法解析为 UnifiedDataset：{type(exc).__name__}", status_code=422) from exc
        try:
            epsg = int(str(region.metricCrs).split(":")[1])
        except Exception as exc:  # noqa: BLE001
            raise AppError("SPATIAL_ANALYSIS_FAILED", "区域米制 CRS 无法解析", status_code=500) from exc
        region_geom = shape_from_geojson(region.geometry)
        facilities = _dataset_points(parsed_pharmacies)
        try:
            coverage = analyze_euclidean_coverage(
                region_geom,
                facilities,
                float(threshold_meters),
                epsg=epsg,
                buffer_resolution=int(strategy.internal.get("bufferResolution", 16)),
            )
            anchors = _dataset_points(parsed_anchors)
            demand_grid = generate_demand_grid(
                region_geom,
                spacing_meters=float(internal.get("demandGridMeters", 250.0)),
                max_points=int(internal.get("maxDemandPoints", 1800)),
                anchors_lnglat=anchors if anchors else None,
                anchor_influence_radius_meters=float(internal.get("demandAnchorInfluenceRadiusMeters", 800.0)),
                weight_floor=float(internal.get("demandWeightFloor", 0.25)),
                epsg=epsg,
            )
        except Exception as exc:  # noqa: BLE001
            from app.spatial.coverage.euclidean import CoverageError

            if isinstance(exc, CoverageError):
                raise AppError("COVERAGE_FAILED", str(exc), {"regionId": region_id}, status_code=422) from exc
            raise
        k = int(new_facility_count)
        base: dict[str, Any] = {
            "regionId": region.regionId,
            "thresholdMeters": float(threshold_meters),
            "requestedFacilityCount": k,
            "demandPointCount": len(demand_grid.points),
            "demandGridBasis": demand_grid.basis,
            "demandGridIsProxy": True,
            "demandGridNotPopulation": True,
            "warnings": list(demand_grid.warnings),
        }
        if k == 0:
            return {
                **base,
                "candidateCount": 0,
                "skipped": True,
                "coverageOnly": True,
                "selectedCandidateIds": [],
                "singlePointTopIds": [],
                "candidates": [],
                "message": "newFacilityCount=0：仅分析现状，不生成候选点/不评分、不运行 MCLP",
            }
        water_metric = _union_metric(parsed_water, epsg)
        roads_metric = _union_metric(parsed_roads, epsg)
        result = _generate_candidates(
            uncovered_metric=coverage.uncovered_metric,
            epsg=epsg,
            existing_lnglat=facilities,
            demand_points=demand_grid.points,
            threshold_meters=float(threshold_meters),
            grid_spacing_meters=float(internal.get("candidateGridMeters", 500.0)),
            max_candidates=int(internal.get("maxCandidates", 80)),
            min_distance_to_existing_meters=float(internal.get("minDistanceToExistingMeters", 80.0)),
            water_exclusion_buffer_meters=float(internal.get("waterExclusionBufferMeters", 30.0)),
            water_metric=water_metric,
            roads_metric=roads_metric,
            scoring_weights=strategy.weights,
            scoring_version=strategy.scoring_version,
            road_score_decay_meters=float(internal.get("roadScoreDecayMeters", 300.0)),
            facility_label=strategy.facilityLabel,
            limitations_common=strategy.disclaimers,
        )
        return {
            **base,
            "candidateCount": len(result.candidates),
            "skipped": False,
            "coverageOnly": False,
            "selectedCandidateIds": [],
            "singlePointTopIds": [c.candidateId for c in result.candidates[:5]],
            "candidates": [c.api_item() for c in result.candidates],
            "scoring": {
                "version": result.scoringVersion,
                "weightsOriginal": result.weights_original,
                "weightsApplied": result.weights_applied,
                "unavailableDimensions": result.unavailable_dimensions,
            },
            "hardConstraints": result.hardConstraints,
            "baselineCoverageRatio": result.baselineCoverageRatio,
            "warnings": [*demand_grid.warnings, *result.warnings],
            "note": "仅为单点评分候选（候选点不是可建设地块/审批结论）；未运行 MCLP 组合优化与 What-if。",
        }

    # ------------------------------------------------------------ optimization.solve_mclp
    def solve_mclp(
        self,
        weights: list[float],
        covering: list[list[int]],
        k: int,
        *,
        time_limit_seconds: float | None = None,
        candidate_count: int | None = None,
    ) -> dict[str, Any]:
        """通用最大覆盖选址求解工具：输入需求权重与覆盖矩阵，调用既有 solve_mclp（不重算 GIS）。"""
        from app.spatial.optimization.mclp import solve_mclp as _solve

        if len(weights) != len(covering):
            raise AppError(
                "MCLP_INPUT_INVALID",
                f"weights（{len(weights)}）与 covering（{len(covering)}）长度必须一致",
                status_code=422,
            )
        limit = float(time_limit_seconds if time_limit_seconds is not None else self.settings.mclp_time_limit_seconds)
        solution = _solve(weights, covering, int(k), time_limit_seconds=limit, candidate_count=candidate_count)
        return {"solution": solution.summary(), "timeLimitSeconds": limit}

    # ------------------------------------------------------------ environment.detect
    def detect_environment(
        self,
        region_id: str,
        datasets: dict[str, Any],
        *,
        network_stats: dict[str, Any] | None = None,
        network_diagnostics_reason: str | None = None,
        data_mode: str | None = None,
    ) -> dict[str, Any]:
        if not datasets:
            raise AppError("ENVIRONMENT_INPUT_EMPTY", "datasets 不能为空", status_code=422)
        region = self.region_service.get_region(region_id)
        try:
            parsed: dict[str, UnifiedDataset | None] = {key: UnifiedDataset.model_validate(value) for key, value in datasets.items()}
        except Exception as exc:  # noqa: BLE001
            raise AppError("ENVIRONMENT_INPUT_INVALID", f"datasets 无法解析为 UnifiedDataset：{type(exc).__name__}", status_code=422) from exc
        try:
            epsg = int(str(region.metricCrs).split(":")[1])
        except Exception as exc:  # noqa: BLE001
            raise AppError("SPATIAL_ANALYSIS_FAILED", "区域米制 CRS 无法解析", status_code=500) from exc
        mode = (data_mode or next((ds.data_mode for ds in parsed.values() if ds is not None), None) or "REAL").upper()
        environment = analyze_environment(
            region_area_square_meters=float(region.areaSquareMeters),
            epsg=epsg,
            datasets=parsed,
            network_stats=network_stats,
            network_diagnostics_reason=network_diagnostics_reason,
            data_mode=mode,
        )
        return {"regionId": region.regionId, "environment": environment, "dataMode": mode}

    # ------------------------------------------------------------ explanation.compose
    def compose_explanation(self, evidence: dict[str, Any], template_summary: str | None = None) -> dict[str, Any]:
        from app.application.report_builder import build_report_bundle

        if not isinstance(evidence, dict) or not evidence:
            raise AppError("EXPLANATION_INPUT_INVALID", "缺少结构化证据，无法组织解释", status_code=422)
        summary = template_summary or str(evidence.get("summary") or "")
        if not summary:
            try:
                summary = str(build_report_bundle(evidence)["summary"])
            except Exception as exc:  # noqa: BLE001
                raise AppError("EXPLANATION_INPUT_INVALID", f"无法从证据构建模板摘要：{type(exc).__name__}", status_code=422) from exc
        polished = self.explainer.polish(evidence, summary)
        return {
            "templateSummary": summary,
            "narration": polished.get("narration", summary),
            "llmUsed": bool(polished.get("llmUsed")),
            "validation": polished.get("validation", "TEMPLATE_ONLY"),
            "warning": polished.get("warning"),
            "rejectedNumbers": polished.get("rejectedNumbers", []),
            "audit": polished.get("audit") or {},
        }


__all__ = ["AnalysisToolbox", "VALID_DATA_LAYERS"]
