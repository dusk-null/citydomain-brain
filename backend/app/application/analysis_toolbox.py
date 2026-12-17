"""分析工具应用服务（阶段 8）：为白名单 GIS/数据/解释 Skills 提供无状态/有缓存的 Application 入口。

仅编排既有 Application/Domain 服务与算法，不实现新 GIS 算法：
- locate_region → RegionService.get_region（仅返回视图定位元数据）
- fetch_layer → MapDataService.acquire（按 region+mode+applicationType 缓存本次采集结果，供多个 data.fetch_* 工具复用）
- normalize_datasets → SpatialNormalizer.normalize_all
- detect_environment → app.spatial.environment.analyzer.analyze_environment
- compose_explanation → ExplanationGenerator.polish（只做语言组织，数字回查仍在生成器内）

任务执行图未改为调用这些工具（仍由既有 17 节点 TaskExecutor 运行）；本模块供 SkillRegistry 白名单工具独立调用/测试。
缓存为单 Worker 内存，重启清空；不含取消/失效机制（只读派生数据，不改变原始 Provider 数据）。
"""

from __future__ import annotations

import threading
from typing import Any

from app.application.map_data_service import AcquisitionOutcome
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset
from app.domain.enums import DataMode
from app.spatial.coverage.euclidean import analyze_euclidean_coverage
from app.spatial.environment.analyzer import analyze_environment
from app.spatial.geometry.validator import shape_from_geojson

VALID_DATA_LAYERS = ("pharmacies", "roads", "waterways")


class AnalysisToolbox:
    def __init__(self, *, settings: Any, region_service: Any, map_data: Any, applications: Any, normalizer: Any, explainer: Any) -> None:
        self.settings = settings
        self.region_service = region_service
        self.map_data = map_data
        self.applications = applications
        self.normalizer = normalizer
        self.explainer = explainer
        self._acquisition_cache: dict[tuple[str, str, str], AcquisitionOutcome] = {}
        self._lock = threading.RLock()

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
        application_type: str = "PHARMACY",
    ) -> dict[str, Any]:
        if layer not in VALID_DATA_LAYERS:
            raise AppError("DATA_LAYER_UNSUPPORTED", f"未知数据层：{layer}（支持 {', '.join(VALID_DATA_LAYERS)}）", status_code=422)
        mode_text = (requested_data_mode or self.settings.data_mode or "REAL").upper()
        try:
            mode = DataMode(mode_text)
        except ValueError as exc:
            raise AppError("DATA_MODE_INVALID", f"不支持的 dataMode：{mode_text}", {"allowed": [m.value for m in DataMode]}, status_code=422) from exc
        try:
            strategy = self.applications.get(application_type)
        except Exception as exc:  # noqa: BLE001
            raise AppError("APPLICATION_UNSUPPORTED", f"不支持的行业：{application_type}", {"applicationType": application_type}, status_code=422) from exc
        region = self.region_service.get_region(region_id)
        key = (region.regionId, mode.value, application_type)
        with self._lock:
            outcome = self._acquisition_cache.get(key)
        cache_used = outcome is not None
        if outcome is None:
            # 与任务执行图一致：REAL/AUTO/MOCK 的语义、披露、失败不静默降级均由 MapDataService.acquire 决定
            outcome = self.map_data.acquire(region, mode, strategy)
            with self._lock:
                self._acquisition_cache.setdefault(key, outcome)
                outcome = self._acquisition_cache[key]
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
            "applicationType": application_type,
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
        return {
            "regionId": region.regionId,
            "thresholdMeters": float(threshold_meters),
            "facilityCount": len(facilities),
            "metricEpsg": coverage.metric_epsg,
            "metrics": coverage.metrics(),
            "note": "欧氏距离缓冲口径（非路网可达性/步行时间；非真实人口覆盖率）；仅现状设施覆盖，不包含候选点/MCLP/What-if。",
        }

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
