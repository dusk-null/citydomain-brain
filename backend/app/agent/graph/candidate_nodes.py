"""候选点生成节点（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
from shapely.ops import unary_union

from app.agent.graph.helpers import (
    _baseline_demand_stats,
    _dataset_points,
    _merge_warnings,
    _needs_water_fallback,
    _to_metric_points,
    _union_metric,
)
from app.agent.graph.state import AnalysisState
from app.core.exceptions import AppError
from app.domain.events import utc_now_iso
from app.spatial.accessibility.walking import (
    DEFAULT_MAX_SNAP_METERS,
    compute_walking_accessibility,
    generate_walking_candidate_seeds,
)
from app.spatial.candidates.generator import generate_candidates
from app.spatial.demand.proxy import generate_demand_grid
from app.spatial.geometry.validator import shape_from_geojson
from app.spatial.optimization.mclp import (
    ALGORITHM_NAME as MCLP_NAME,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_VERSION as MCLP_VERSION,
)

logger = logging.getLogger(__name__)

class CandidateNodesMixin:
    def generate_candidates(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "GENERATING_CANDIDATES")
        ws = self._ws(task_id)
        region = ws.region
        coverage = ws.coverage
        if region is None or coverage is None:
            raise AppError("SPATIAL_ANALYSIS_FAILED", "候选点生成缺少覆盖分析结果", status_code=422)
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        internal = strategy.internal
        self._require(
            "candidate_scoring",
            {"region": True, "datasets": bool(ws.datasets), "uncovered_area": True, "demand_grid": True},
        )
        epsg = coverage.metric_epsg
        facilities = _dataset_points(ws.datasets["pharmacies"])
        anchors = _dataset_points(ws.datasets.get("demand_anchors"))
        region_geom = shape_from_geojson(region.geometry)
        threshold = float(state["parameters"]["serviceThresholdMeters"]["effectiveValue"])
        effective_mode = str(state.get("effective_data_mode") or "REAL")

        demand_grid = generate_demand_grid(
            region_geom,
            spacing_meters=float(internal.get("demandGridMeters", 250.0)),
            max_points=int(internal.get("maxDemandPoints", 1800)),
            anchors_lnglat=anchors if anchors else None,
            anchor_influence_radius_meters=float(internal.get("demandAnchorInfluenceRadiusMeters", 800.0)),
            weight_floor=float(internal.get("demandWeightFloor", 0.25)),
            anchor_source_label=("MOCK 演示需求锚点密度代理（模拟生成，非真实数据、非人口数据）" if effective_mode == "MOCK" else None),
            epsg=epsg,
            check_cancel=lambda: self._checkpoint(task_id),
        )
        ws.demand_grid = demand_grid
        self._checkpoint(task_id)
        k = int(state["parameters"]["newFacilityCount"]["effectiveValue"])
        # 阶段 22：生成需求代理网格后，用真实 OSM 道路几何计算现状网络最短路径可达性（k=0 也保留）
        self._compute_network_access(
            task_id,
            ws,
            threshold=threshold,
            epsg=epsg,
            existing_xy=_to_metric_points(facilities, epsg),
            data_mode=str(state.get("effective_data_mode") or "REAL"),
        )

        if k == 0:
            # 仅分析现状（newFacilityCount=0）：生成需求代理基线，但不生成候选点、不做单点评分与 MCLP
            total_weight, baseline_weight, baseline_points, baseline_ratio = _baseline_demand_stats(
                demand_grid.points, facilities, epsg, threshold
            )
            demand_payload = {
                "basis": demand_grid.basis,
                "basisLabel": demand_grid.basis_label,
                "isProxy": True,
                "notPopulation": True,
                "demandPointCount": len(demand_grid.points),
                "spacingMeters": round(demand_grid.spacing_meters, 2),
                "anchorCount": demand_grid.anchor_count,
                "totalDemandWeight": round(total_weight, 6),
                "totalUncoveredWeight": round(max(0.0, total_weight - baseline_weight), 6),
                "baselineCoveredWeight": round(baseline_weight, 6),
                "baselineCoveredPoints": baseline_points,
                "baselineCoverageRatio": round(baseline_ratio, 6),
                "warnings": list(demand_grid.warnings),
            }
            scoring_payload = {
                "version": strategy.scoring_version,
                "weightsOriginal": strategy.weights,
                "weightsApplied": {},
                "unavailableDimensions": [],
                "note": "仅分析现状（newFacilityCount=0）：未生成候选点、未启用单点评分与组合优化",
            }
            candidate_payload = {
                "taskId": task_id,
                "coordinateSystem": "WGS84",
                "coordinateSemantic": "GeoJSON [longitude, latitude]，WGS84（EPSG:4326）",
                "items": [],
                "candidateCount": 0,
                "suggestedFacilityCount": 0,
                "selectedFacilityCount": 0,
                "candidateAudit": {
                    "rawCandidateCount": None,
                    "afterRegionFilterCount": None,
                    "afterConstraintFilterCount": None,
                    "afterDeduplicationCount": None,
                    "afterGeometryValidationCount": None,
                    "finalCandidateCount": 0,
                    "mclpInputCandidateCount": None,
                    "mclpSelectedCount": None,
                    "filterReasonCounts": {},
                    "stages": [
                        {"stage": "RAW_GENERATION", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                        {"stage": "MCLP_INPUT", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                        {"stage": "MCLP_SELECTION", "executed": False, "count": None, "reason": "COVERAGE_ONLY"},
                    ],
                    "notes": "newFacilityCount=0 的用户显式覆盖-only分析：候选生成与 MCLP 均未执行，未执行阶段为 null。",
                },
                "selectionMethod": "NONE_COVERAGE_ONLY",
                "algorithmName": MCLP_NAME,
                "algorithmVersion": MCLP_VERSION,
                "optimizationStatus": "SKIPPED_COVERAGE_ONLY",
                "optimizationSummary": None,
                "optimizationMessage": "newFacilityCount=0：仅分析现状覆盖，不启用候选点生成与组合优化",
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "requestedFacilityCount": 0,
                "whatIf": [],
                "coverageOnly": True,
                "scoring": scoring_payload,
                "demandGrid": demand_payload,
                "baselineCoverageRatio": round(baseline_ratio, 6),
                "limitations": list(strategy.disclaimers),
                "generatedAt": utc_now_iso(),
            }
            ws.candidate_result = None
            ws.candidate_payload = candidate_payload
            ws.selection_method = "NONE_COVERAGE_ONLY"
            warnings = _merge_warnings(state.get("warnings"), demand_grid.warnings)
            skip_message = "newFacilityCount=0：仅分析现状覆盖，不启用候选点生成、单点评分与 MCLP 组合优化"
            optimization_skip_summary = {
                "status": "SKIPPED_COVERAGE_ONLY",
                "hasSolution": False,
                "selectionMethod": "NONE_COVERAGE_ONLY",
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "objectiveValue": 0.0,
                "gap": None,
                "solveTimeMs": 0.0,
                "whatIfCount": 0,
                "coverageOnly": True,
                "message": skip_message,
            }
            self.publisher.publish(
                task_id,
                "candidates_generated",
                {
                    "candidateCount": 0,
                    "skipped": True,
                    "coverageOnly": True,
                    "reason": "newFacilityCount=0：仅分析现状，不启用候选点生成与选址评分",
                    "demandGrid": demand_payload,
                    "scoring": scoring_payload,
                },
            )
            # 任务内动态编排：k=0 时计划已将 run_optimization 标为 SKIP（路由直接到 build_evidence）；
            # 为保持事件契约（candidates_generated → optimization_completed）与状态字段完整，这里补发跳过事件与摘要。
            self.publisher.publish(
                task_id,
                "optimization_completed",
                {
                    "optimization": optimization_skip_summary,
                    "selectionMethod": "NONE_COVERAGE_ONLY",
                    "selectedCandidateIds": [],
                    "selectedCount": 0,
                    "whatIfScenarios": [],
                    "skipped": True,
                    "orchestratedSkip": True,
                    "message": skip_message,
                },
            )
            return {
                "candidates_summary": {
                    "candidateCount": 0,
                    "skipped": True,
                    "coverageOnly": True,
                    "singlePointTopIds": [],
                    "scoring": scoring_payload,
                    "demandGrid": demand_payload,
                },
                "optimization_summary": optimization_skip_summary,
                "warnings": warnings,
            }

        water_metric = _union_metric(ws.datasets.get("waterways"), epsg)
        roads_metric = _union_metric(ws.datasets.get("roads"), epsg)
        fallback_water_warnings: list[str] = []
        water_dataset = ws.datasets.get("waterways")
        water_meta = (water_dataset.meta if water_dataset is not None else {}) or {}
        water_completeness = str(water_meta.get("waterCompleteness") or ("UNAVAILABLE" if water_dataset is None else "UNKNOWN"))
        # 不能因为存在一条河流就认为整个区域水体完整：只有 provider 明确返回 COMPLETE 才跳过近似兜底。
        needs_water_fallback = _needs_water_fallback(str(state.get("effective_data_mode") or "REAL"), water_metric, water_meta)
        if needs_water_fallback:
            fallback_radius = float(internal.get("waterPoiFallbackRadiusMeters", 250.0))
            fallback_metric = self._amap_water_exclusion_metric(ws, epsg, fallback_radius)
            if fallback_metric is not None:
                had_exact_water = water_metric is not None and not water_metric.is_empty
                water_metric = unary_union([water_metric, fallback_metric]) if had_exact_water else fallback_metric
                fallback_water_warnings.append(
                    f"OSM 水系数据{'不完整' if had_exact_water else '缺失或为空'}（completeness={water_completeness}）："
                    f"已{'额外' if had_exact_water else ''}用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带作为候选点水体排除近似"
                    "（只用于避开明显公园/湖面，不等同真实水体边界；近似范围不等同精确湖泊边界）"
                )
                if water_dataset is not None:
                    updated_meta = dict(water_meta)
                    updated_meta["waterFallbackApplied"] = True
                    updated_meta["approximateWaterExclusion"] = True
                    provenance = dict(updated_meta.get("provenance") or {})
                    if provenance:
                        provenance["approximate"] = True
                        provenance["degradationReason"] = "；".join(
                            part for part in (str(provenance.get("degradationReason") or ""), fallback_water_warnings[-1]) if part
                        )
                        updated_meta["provenance"] = provenance
                    water_dataset.meta = updated_meta
                    water_dataset.warnings = [*water_dataset.warnings, fallback_water_warnings[-1]]
                    water_dataset.quality_status = "DEGRADED" if water_dataset.feature_count > 0 else "INSUFFICIENT"
            else:
                fallback_water_warnings.append(
                    f"OSM 水系数据不完整或缺失（completeness={water_completeness}）且高德公园/湖泊 POI 兜底无可用约束："
                    "候选点未完整执行水体排除，可能落在湖区/公园，须实地核查"
                )
        effective_mode = str(state.get("effective_data_mode") or "REAL")
        self._build_ws_walking_network(ws, epsg, effective_mode)
        road_seed_points: list[tuple[float, float]] = []
        if effective_mode == "REAL" and ws.walking_network is not None and ws.walking_network.available:
            try:
                effective_existing_xy = _to_metric_points(facilities, epsg)
                seed_demand_xy = np.asarray([(p.x, p.y) for p in demand_grid.points], dtype=float) if demand_grid.points else np.empty((0, 2), dtype=float)
                seed_weights = np.asarray([p.weight for p in demand_grid.points], dtype=float) if demand_grid.points else np.empty(0, dtype=float)
                baseline_walk, _baseline_matrix = compute_walking_accessibility(
                    ws.walking_network,
                    demand_xy=seed_demand_xy,
                    demand_weights=seed_weights,
                    facility_xy=effective_existing_xy,
                    candidate_xy=np.empty((0, 2), dtype=float),
                    threshold_meters=threshold,
                    max_snap_meters=float(strategy.internal.get("walkingMaxSnapMeters", DEFAULT_MAX_SNAP_METERS)),
                    data_mode=effective_mode,
                )
                blind_xy: list[tuple[float, float]] = []
                blind_weights: list[float] = []
                for rec in baseline_walk.get("demandRecords") or []:
                    idx = int(rec.get("demandIndex", -1))
                    if 0 <= idx < len(seed_demand_xy) and rec.get("snapped") and not rec.get("baselineCovered"):
                        blind_xy.append((float(seed_demand_xy[idx][0]), float(seed_demand_xy[idx][1])))
                        blind_weights.append(float(seed_weights[idx]))
                # 真实路网服务盲点优先；若所有可吸附需求已覆盖，则仍沿道路采样所有需求影响。
                if blind_xy:
                    seed_demand_xy = np.asarray(blind_xy, dtype=float)
                    seed_weights = np.asarray(blind_weights, dtype=float)
                road_seed_points = generate_walking_candidate_seeds(
                    ws.walking_network,
                    coverage.region_metric,
                    grid_spacing_meters=float(internal.get("candidateGridMeters", 500.0)),
                    max_candidates=int(internal.get("maxCandidates", 80)),
                    demand_xy=seed_demand_xy,
                    demand_weights=seed_weights,
                    water_metric=water_metric,
                    existing_xy=effective_existing_xy,
                    min_distance_to_existing_meters=float(internal.get("minDistanceToExistingMeters", 80.0)),
                    demand_influence_meters=max(100.0, min(1000.0, threshold * 0.75)),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("路网候选种子生成失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
                road_seed_points = []
        candidate_result = generate_candidates(
            uncovered_metric=coverage.uncovered_metric,
            epsg=epsg,
            existing_lnglat=facilities,
            demand_points=demand_grid.points,
            threshold_meters=threshold,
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
            region_metric=coverage.region_metric,
            road_candidate_points_metric=road_seed_points if road_seed_points else None,
            check_cancel=lambda: self._checkpoint(task_id),
        )
        ws.candidate_result = candidate_result
        warnings = _merge_warnings(state.get("warnings"), demand_grid.warnings, fallback_water_warnings, candidate_result.warnings)
        candidate_summary = {
            "candidateCount": len(candidate_result.candidates),
            "singlePointTopIds": [c.candidateId for c in candidate_result.candidates[:5]],
            "candidateAudit": candidate_result.audit,
            "scoring": {
                "weightsOriginal": candidate_result.weights_original,
                "weightsApplied": candidate_result.weights_applied,
                "unavailableDimensions": candidate_result.unavailable_dimensions,
                "version": candidate_result.scoringVersion,
            },
            "hardConstraints": candidate_result.hardConstraints,
        }
        demand_summary = {
            "pointCount": len(demand_grid.points),
            "spacingMeters": round(demand_grid.spacing_meters, 2),
            "basis": demand_grid.basis,
            "basisLabel": demand_grid.basis_label,
            "anchorCount": demand_grid.anchor_count,
            "totalWeight": demand_grid.total_weight,
            "baselineCoveredWeight": candidate_result.baselineCoveredWeight,
            "baselineCoverageRatio": candidate_result.baselineCoverageRatio,
            "isProxy": True,
            "notPopulation": True,
        }
        self.publisher.publish(
            task_id,
            "candidates_generated",
            {
                "candidateCount": len(candidate_result.candidates),
                "candidateAudit": candidate_result.audit,
                "singlePointTopIds": [c.candidateId for c in candidate_result.candidates[:5]],
                "demandGrid": demand_summary,
                "scoring": candidate_summary["scoring"],
                "candidateLimit": int(internal.get("maxCandidates", 80)),
                "note": "candidates_generated 仅表示单点评分候选已生成；推荐组合在 optimization_completed 中给出",
            },
        )
        return {
            "candidates_summary": {**candidate_summary, "demandGrid": demand_summary},
            "warnings": warnings,
        }
