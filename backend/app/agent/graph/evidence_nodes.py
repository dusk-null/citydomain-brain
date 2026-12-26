"""证据包构建节点（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

import logging
from typing import Any

from app.agent.graph.helpers import (
    _merge_warnings,
)
from app.agent.graph.state import AnalysisState
from app.application.report_builder import TEMPLATE_VERSION
from app.core.exceptions import AppError
from app.domain.provenance import provenance_from_meta
from app.spatial.coverage.euclidean import (
    ALGORITHM_NAME as COVERAGE_ALGORITHM,
)
from app.spatial.coverage.euclidean import (
    ALGORITHM_VERSION as COVERAGE_VERSION,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_NAME as MCLP_NAME,
)
from app.spatial.optimization.mclp import (
    ALGORITHM_VERSION as MCLP_VERSION,
)
from app.spatial.optimization.road_multiobjective import (
    ROAD_MULTI_OBJECTIVE_NAME,
    ROAD_MULTI_OBJECTIVE_VERSION,
)

logger = logging.getLogger(__name__)

class EvidenceNodesMixin:
    def build_evidence(self, state: AnalysisState) -> dict[str, Any]:
        task_id = state["task_id"]
        self._enter(task_id, "BUILDING_EVIDENCE")
        ws = self._ws(task_id)
        strategy = self.applications.get(state.get("application_type") or self.applications.default_type())
        coverage_metrics = ws.coverage.metrics() if ws.coverage else {}
        candidate_result = ws.candidate_result
        solution = ws.optimization
        demand_grid = ws.demand_grid
        environment = ws.environment or {}
        effective_mode = state.get("effective_data_mode", "REAL")
        requested_mode = state.get("requested_data_mode", "REAL")
        outcome = ws.acquisition
        region = ws.region
        region_meta = region.api_dump()
        region_meta.pop("geometry", None)

        datasets_meta = [ds.metadata() for ds in ws.datasets.values()]
        provenance_items: list[dict[str, Any]] = []
        for dataset_key, dataset in ws.datasets.items():
            provenance_items.append(
                {
                    "dataset": dataset_key,
                    "datasetId": dataset.dataset_id,
                    "datasetType": dataset.dataset_type,
                    "provider": dataset.provider,
                    "dataMode": dataset.data_mode,
                    "qualityStatus": dataset.quality_status,
                    **provenance_from_meta(dataset.meta, default_source=dataset.provider),
                    "warnings": list(dataset.warnings),
                }
            )
        source_summaries: list[str] = []
        seen_sources: set[tuple[Any, ...]] = set()
        for item in provenance_items:
            signature = (
                item.get("provider"),
                item.get("datasetType"),
                item.get("retrievalMethod"),
                item.get("fetchedAt"),
                item.get("completeness"),
                bool(item.get("approximate")),
            )
            if signature in seen_sources:
                continue
            seen_sources.add(signature)
            source_summaries.append(
                f"{item.get('provider')}/{item.get('datasetType')}：source={item.get('dataSource')}，method={item.get('retrievalMethod')}，"
                f"status={item.get('retrievalStatus')}，fetchedAt={item.get('fetchedAt') or '未记录'}，"
                f"completeness={item.get('completeness')}，approximate={bool(item.get('approximate'))}"
            )
        temporal_note = (
            "数据来源/获取时间/完整性取自各数据集 provenance：" + "；".join(source_summaries) + "。未进行外部独立时效性验证。"
            if provenance_items
            else "无数据集 provenance 可披露；未进行外部独立时效性验证。"
        )
        warnings = _merge_warnings(
            state.get("warnings"),
            [w for ds in ws.datasets.values() for w in ds.warnings],
            environment.get("warnings"),
        )
        network_access = ws.network_access or {}
        network_available = bool(network_access.get("available"))
        walking_quality_primary = bool(
            (ws.walking_access or {}).get("available")
            and (ws.candidate_payload or {}).get("analysisMode") == "WALKING_NETWORK"
        )
        if walking_quality_primary:
            network_check = {
                "name": "networkCoverage",
                "status": "AVAILABLE_PRIMARY_WALKING",
                "note": (
                    "主选址已使用真实 OSM 步行路网边吸附与最短路覆盖矩阵（阈值 "
                    f"{network_access.get('thresholdMeters', coverage_metrics.get('thresholdMeters'))} 米）；"
                    "步行时间为路网阻抗（含过街等待/台阶/路面/坡度(OSM 标签或 DEM)折算，可选车行路况代理）/基准步速估算，不是实时步行导航；面积覆盖率仍是欧氏缓冲区口径，仅作现状面积参照。"
                ),
            }
        else:
            network_check = {
                "name": "networkCoverage",
                "status": "AVAILABLE_AUXILIARY" if network_available else "NOT_AVAILABLE",
                "note": (
                    f"真实 OSM 路网最短路径可达性已作为辅助指标计算（阈值 {network_access.get('thresholdMeters')} 米，"
                    "非步行时间/非主优化口径）；主覆盖指标仍是欧氏距离缓冲区覆盖率（显式欧氏降级模式）。"
                    if network_available
                    else "网络最短路径可达性不可用（无可用路网或吸附失败）；主覆盖指标为欧氏距离缓冲区覆盖率，不代表真实道路可达性。"
                ),
            }
        overall = "GOOD"
        if effective_mode == "MOCK":
            overall = "DEGRADED"
        if any(ds.quality_status != "GOOD" for ds in ws.datasets.values()):
            overall = "DEGRADED"
        quality_report = {
            "overallStatus": overall,
            "isMock": effective_mode == "MOCK",
            "requestedDataMode": requested_mode,
            "effectiveDataMode": effective_mode,
            "fallback": outcome.fallback if outcome else None,
            "dataModeDisclosure": (
                "本次结果显式使用 MOCK 模拟数据，仅用于演示，不代表任何真实地理事实或真实人口分布" if effective_mode == "MOCK" else "本次结果使用 REAL 真实数据源；获取失败不会静默切换 MOCK"
            ),
            "datasets": datasets_meta,
            "provenance": provenance_items,
            "checks": [
                {
                    "name": "coordinateNormalization",
                    "status": "PASSED",
                    "note": "内部统一 WGS84；GCJ-02 数据逐点专用偏移转换，WGS84 数据不重复偏移",
                },
                {
                    "name": "geometryValidity",
                    "status": "REPAIRED" if (region and region.repairOperations) else "PASSED",
                    "repairs": region.repairOperations if region else [],
                },
                {
                    "name": "regionClipping",
                    "status": "PASSED",
                    "note": "POI 按区域 covers 过滤；道路/水系/桥梁按区域 intersection 裁剪",
                },
                {"name": "dataCompleteness", "status": overall, "note": "各数据集要素数与质量状态见 datasets"},
                {
                    "name": "dataModeDisclosure",
                    "status": effective_mode,
                    "fallbackApplied": bool(outcome and outcome.fallback),
                },
                {
                    "name": "networkDiagnostics",
                    "status": (environment.get("network") or {}).get("status", "NOT_AVAILABLE"),
                },
                network_check,
                {
                    "name": "populationData",
                    "status": "NOT_AVAILABLE",
                    "note": "无可靠人口栅格/统计数据，需求为代理估计",
                },
                {
                    "name": "landUseData",
                    "status": "NOT_AVAILABLE",
                    "note": "无土地用途/产权/规划审批/禁建区数据，候选点不等于可建设地块",
                },
                {
                    "name": "temporalFreshness",
                    "status": "UNKNOWN",
                    "note": temporal_note,
                },
            ],
            "warnings": warnings,
        }

        coverage_only = state.get("parameters", {}).get("newFacilityCount", {}).get("effectiveValue") == 0
        limitations: list[str] = []
        for item in strategy.disclaimers:
            if item not in limitations:
                limitations.append(item)
        walking_primary_for_limits = bool(
            not coverage_only
            and (ws.walking_access or {}).get("available")
            and (ws.candidate_payload or {}).get("analysisMode") == "WALKING_NETWORK"
        )
        if walking_primary_for_limits:
            environment = dict(environment or {})
            environment["networkCoverageEnabled"] = True
            environment["networkCoverageNote"] = (
                "主选址模型已启用真实 OSM 步行路网边吸附与分层多目标优化；"
                "面积覆盖率仍是欧氏缓冲区口径，仅作现状面积参照，不等同于路网可达性。"
            )
            environment["networkCoverageMode"] = "WALKING_NETWORK"
        extras = [
            (
                "主选址使用真实 OSM 步行路网最短路口径（边吸附、吸附连接距离计入、路网阻抗含过街等待/台阶/路面/坡度(OSM 标签或 DEM)折算"
                "与可选车行路况代理系数，基准步速估算），不是实时导航或个人出行时间；"
                "面积覆盖率仍为欧氏距离缓冲区口径，仅作现状面积参照，不能与路网覆盖率混用。"
                if walking_primary_for_limits
                else
                f"主覆盖与 MCLP 采用欧氏距离（{coverage_metrics.get('thresholdMeters')} 米）缓冲口径（当前为显式欧氏降级模式），不代表步行/驾车时间或实际消费行为；"
                "真实 OSM 道路最短路径可达性作为辅助指标单独披露于 metrics.networkAccessibility，不替换主解。"
            ),
            environment.get("bridgeEvidenceNote", ""),
            environment.get("networkCoverageNote", ""),
            "需求代理网格不是人口数据；面积覆盖率与需求加权（代理）覆盖率分母不同，不得混用。",
        ]
        if effective_mode == "MOCK":
            extras.append("数据模式为 MOCK：所有空间数据由程序模拟生成，仅用于功能演示，不能用于任何现实决策。")
        roads_dataset = ws.datasets.get("roads")
        if roads_dataset is None or roads_dataset.feature_count == 0:
            road_provenance = provenance_from_meta(roads_dataset.meta if roads_dataset is not None else {}, default_source="OSM")
            extras.append(
                f"道路数据缺失（OSM 实时来源 {road_provenance.get('retrievalMethod') or 'UNKNOWN'}，"
                f"状态 {road_provenance.get('retrievalStatus') or 'UNKNOWN'}）："
                f"{road_provenance.get('degradationReason') or '实时 OSM 数据源未返回可用道路/可能无法覆盖该区域'}。"
                f"本次未计算道路密度、路网连通性与道路可达性评分；覆盖与候选评分仅基于真实{strategy.facilityLabel} POI、需求代理与欧氏距离，未使用 MOCK 数据替代。"
            )
        water_dataset = ws.datasets.get("waterways")
        water_meta = (water_dataset.meta if water_dataset is not None else {}) or {}
        water_completeness = str(water_meta.get("waterCompleteness") or ("UNAVAILABLE" if water_dataset is None else "UNKNOWN"))
        fallback_radius = float(strategy.internal.get("waterPoiFallbackRadiusMeters", 250.0))
        water_fallback_applied = bool(water_meta.get("waterFallbackApplied")) or any("公园/湖泊/水库/湿地" in str(item) for item in (state.get("warnings") or []))
        if water_dataset is None or water_dataset.feature_count == 0:
            if water_fallback_applied:
                extras.append(
                    f"OSM 水系数据缺失或为空（completeness={water_completeness}）：已用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带近似排除明显公园/湖面；"
                    "该近似不等同真实水体边界，其余河道/小水体仍可能未覆盖，推荐点必须实地踏勘核查，不能直接作为选址结论。"
                )
            else:
                extras.append(
                    f"水系数据缺失或不可用（completeness={water_completeness}）：候选点未完整执行水体排除/滨水风险筛查，可能落在湖泊、河道、公园等不可建设范围；候选点（尤其推荐点）必须实地踏勘核查，不能直接作为选址结论。"
                )
        elif water_fallback_applied or water_meta.get("approximateWaterExclusion"):
            extras.append(
                f"OSM 水系数据不完整（completeness={water_completeness}）：保留已获取的真实 OSM 水系几何，并额外用高德「公园/湖泊/水库/湿地」POI 的 {fallback_radius:g} 米缓冲带近似补漏；"
                "该近似不等同真实水体边界，不能作为精确湖泊边界；推荐点必须实地踏勘核查。"
            )
        elif water_completeness != "COMPLETE":
            extras.append(
                f"OSM 水系数据不完整（completeness={water_completeness}）：未获得有效近似兜底，候选点可能落入未解析的湖泊/河道/公园；必须实地踏勘核查，不能直接作为选址结论。"
            )
        if coverage_only:
            extras.append("本次仅分析现状（newFacilityCount=0）：未生成候选点，未启用单点评分与 MCLP 组合优化，不提供选址推荐。")
        elif solution is not None and not solution.has_solution:
            if solution.status == "NO_UNMET_DEMAND":
                extras.append(
                    f"组合优化状态为 NO_UNMET_DEMAND（{solution.message}）：现状覆盖充分，无新增需求；"
                    "未生成候选点，不提供新增选址推荐，不可将面积配额初始估算当作已验证建设需求。"
                )
            else:
                extras.append(f"组合优化状态为 {solution.status}（{solution.message}）：候选点只按单点评分排序，不得称为组合最优或直接作为推荐方案。")
        if ws.scenarios:
            extras.append("What-if 为同一数据快照与模型假设下的确定性对比，不是对未来真实结果的保证。")
        network_access = ws.network_access or {}
        walking_access_payload = ws.walking_access or {}

        def _is_walking_primary() -> bool:
            return bool(ws.candidate_payload and ws.candidate_payload.get("analysisMode") == "WALKING_NETWORK" and walking_access_payload.get("available"))

        if network_access:
            if network_access.get("available"):
                if _is_walking_primary():
                    extras.append(
                        "metrics.networkAccessibility 为旧版道路几何节点网络的向后兼容辅助诊断（最近顶点吸附、无步行时间、未作为主模型）；"
                        "本次主选址模型为 metrics.walkingAccessibility：OSM 步行边吸附+路网距离覆盖矩阵+分层多目标 CP-SAT。"
                    )
                else:
                    extras.append(
                        "网络可达性=基于 OSM 道路几何构网的最短路径长度（米）与需求代理权重口径；"
                        "未建模道路等级限速、单行、拥堵、步行时间，且只覆盖可吸附到道路节点的需求点；当前主优化为显式欧氏降级模式。"
                    )
                for item in network_access.get("warnings") or []:
                    extras.append(str(item))
            else:
                extras.append("网络可达性辅助指标不可用：" + "；".join(str(w) for w in (network_access.get("warnings") or [])))
        if walking_access_payload:
            if walking_access_payload.get("available"):
                extras.append(
                    f"主选址模型：真实 OSM 步行道路图边吸附+无向加权最短路，阻抗（等效步行米）= 需求点吸附连接距离 + 路网最短路径阻抗 + 候选/{strategy.facilityLabel}吸附连接距离；"
                    "边权=几何长度×台阶/路面/坡度(incline 标签或 DEM 端点高差)系数 + 过街等待"
                    "（OSM highway=crossing 信号灯/斑马线/无控制节点，按基准步速折算等效米数），可按车行路况代理系数放大；"
                    "坡度来源、DEM 采样状态与实时路况匹配状态以 quality 字段为准；实时路况仅高德机动车口径代理（非实时步行人流），"
                    "未接入的拥堵/施工封闭在模型限制中披露，不是实时导航或真实个人出行时间；"
                    "不连通分量仅按 ≤ 阈值最小几何间隙虚拟桥接（virtualGapBridge）并单独披露，不是真实道路；"
                    "候选点仅是真实道路边采样的潜在空间位置，不代表可建设用地/产权/规划许可，也不是真实人口或消费需求。"
                )
                extras.append(
                    "主模型为分层字典序多目标：1) 最大化增量路网覆盖代理权重；2) 在覆盖最优下最小化加权平均出行距离；"
                    "3) 在平均距离不劣化下最小化最差出行距离；4) 在不劣化上述目标下最小化候选点共同覆盖需求的服务重叠（非固定距离阈值）。"
                    "同一距离矩阵上另独立求解标准 p-Median（最小化加权出行距离）与 p-Center（最小化最差距离）作为对照披露（standaloneSolvers），不替代主推荐；"
                    "各阶段均披露状态、指标与限制；不是把不同单位随意相加的单一分数。"
                )
                for item in walking_access_payload.get("warnings") or []:
                    extras.append(str(item))
                for item in walking_access_payload.get("dataQualityLimitations") or []:
                    extras.append(str(item))
            else:
                extras.append(
                    "真实步行路网不可用或未启用（" + str(walking_access_payload.get("status") or "NO_WALKING_NETWORK") + "）："
                    "主优化显式降级为欧氏距离模式；未估算步行时间，不将欧氏距离结果称为步行可达性优化。"
                )
        for item in extras:
            if item and item not in limitations:
                limitations.append(item)

        if demand_grid is None or ws.candidate_payload is None:
            raise AppError("SPATIAL_ANALYSIS_FAILED", "证据构建缺少需求网格或候选/优化结果", status_code=500)
        if not coverage_only and (candidate_result is None or solution is None):
            raise AppError("SPATIAL_ANALYSIS_FAILED", "证据构建缺少候选或优化结果", status_code=500)

        algorithms = [
            {
                "role": "覆盖分析",
                "name": COVERAGE_ALGORITHM,
                "version": COVERAGE_VERSION,
                "config": {
                    "thresholdMeters": coverage_metrics.get("thresholdMeters"),
                    "bufferResolution": strategy.internal.get("bufferResolution", 16),
                    "metricCrs": coverage_metrics.get("metricCrs"),
                    "distanceType": "EUCLIDEAN",
                },
            },
            {
                "role": "需求代理网格",
                "name": "ADAPTIVE_GRID_PROXY",
                "version": "1.0.0",
                "config": {
                    "spacingMeters": round(demand_grid.spacing_meters, 2),
                    "maxPoints": strategy.internal.get("maxDemandPoints"),
                    "basis": demand_grid.basis,
                    "anchorCount": demand_grid.anchor_count,
                    "weightFloor": strategy.internal.get("demandWeightFloor"),
                    "maxDemandPoints": strategy.internal.get("maxDemandPoints"),
                },
            },
        ]
        if not coverage_only and candidate_result is not None:
            walking_algo_primary = bool(ws.candidate_payload and ws.candidate_payload.get("analysisMode") == "WALKING_NETWORK" and (ws.walking_access or {}).get("available"))
            algorithms.extend(
                [
                    {
                        "role": "候选点单点评分",
                        "name": "SINGLE_POINT_WEIGHTED_SCORE",
                        "version": candidate_result.scoringVersion,
                        "config": {
                            "weightsOriginal": candidate_result.weights_original,
                            "weightsApplied": candidate_result.weights_applied,
                            "unavailableDimensions": candidate_result.unavailable_dimensions,
                            "hardConstraints": candidate_result.hardConstraints,
                        },
                    },
                    {
                        "role": "组合优化",
                        "name": ROAD_MULTI_OBJECTIVE_NAME if walking_algo_primary else MCLP_NAME,
                        "version": ROAD_MULTI_OBJECTIVE_VERSION if walking_algo_primary else MCLP_VERSION,
                        "config": {
                            "k": state["parameters"]["newFacilityCount"]["effectiveValue"],
                            "timeLimitSeconds": self.settings.mclp_time_limit_seconds,
                            "numSearchWorkers": 1,
                            "objective": (
                                "lexicographic: max incremental walking coverage; "
                                "min weighted mean travel distance (p-Median surrogate); "
                                "min worst travel distance (p-Center); min shared-demand overlap; sum y <= k"
                                if walking_algo_primary
                                else "maximize sum_i w_i y_i (explicit Euclidean fallback)"
                            ),
                            "analysisMode": "WALKING_NETWORK" if walking_algo_primary else "EUCLIDEAN_FALLBACK",
                        },
                    },
                ]
            )
        algorithms.extend(
            [
                {
                    "role": "环境诊断",
                    "name": "ENVIRONMENT_SUMMARY",
                    "version": "1.0.0",
                    "config": {"networkType": "walking", "networkCoverageEnabled": True, "networkCoverageMode": "WALKING_IF_AVAILABLE_ELSE_EXPLICIT_FALLBACK"},
                },
                {
                    "role": "报告模板",
                    "name": "EVIDENCE_TEMPLATE",
                    "version": TEMPLATE_VERSION,
                    "config": {"deterministic": True},
                },
            ]
        )
        if coverage_only:
            optimization_payload = {
                "status": "SKIPPED_COVERAGE_ONLY",
                "hasSolution": False,
                "selectionMethod": ws.selection_method,
                "selectedCandidateIds": [],
                "selectedCount": 0,
                "objectiveValue": 0.0,
                "gap": None,
                "solveTimeMs": 0.0,
                "whatIfCount": 0,
                "coverageOnly": True,
                "message": ws.candidate_payload.get("optimizationMessage", "仅分析现状，未启用选址优化"),
            }
        else:
            optimization_payload = {
                **solution.summary(),  # type: ignore[union-attr]
                "selectionMethod": ws.selection_method,
                "selectedCandidateIds": list(ws.candidate_payload["selectedCandidateIds"]),
                "selectedCount": len(ws.candidate_payload["selectedCandidateIds"]),
                "analysisMode": "WALKING_NETWORK" if ws.candidate_payload.get("analysisMode") == "WALKING_NETWORK" else "EUCLIDEAN_FALLBACK",
                "requestedFacilityCount": int(ws.candidate_payload.get("requestedFacilityCount", 0) or 0),
                "candidateCount": int(ws.candidate_payload.get("candidateCount", 0) or 0),
                "candidateShortfall": int(ws.candidate_payload.get("candidateShortfall", 0) or 0),
                "selectionShortfall": int(ws.candidate_payload.get("selectionShortfall", 0) or 0),
            }
        metrics_payload = {
            "coverage": coverage_metrics,
            "demandProxy": ws.candidate_payload["demandGrid"],
            "optimization": optimization_payload,
            "whatIf": ws.scenarios,
            "walkingAccessibility": ws.walking_access or {
                "available": False,
                "status": "NOT_COMPUTED",
                "warnings": ["本次未计算步行可达性（可能为覆盖-only任务）"],
            },
            "networkAccessibility": ws.network_access or {"available": False, "status": "NOT_AVAILABLE"},
            "facilityCounts": {
                "suggestedFacilityCount": ws.candidate_payload.get("suggestedFacilityCount", 0),
                "candidateCount": int(ws.candidate_payload.get("candidateCount", 0) or 0),
                "selectedFacilityCount": int(ws.candidate_payload.get("selectedFacilityCount", 0) or 0),
                "requestedFacilityCount": int(ws.candidate_payload.get("requestedFacilityCount", 0) or 0),
            },
        }
        top_candidates = (
            [
                {
                    "candidateId": c.candidateId,
                    "rank": c.rank,
                    "score": c.score,
                    "selectedByOptimization": c.selectedByOptimization,
                    "estimatedNewDemandWeight": round(c.estimatedNewDemandWeight, 6),
                    "reasons": list(c.reasons[:3]),
                    "limitations": list(c.limitations[:2]),
                }
                for c in candidate_result.candidates[:5]
            ]
            if candidate_result is not None
            else []
        )
        data_mode_payload = {
            "requestedDataMode": requested_mode,
            "effectiveDataMode": effective_mode,
            "fallback": outcome.fallback if outcome else None,
            "disclosure": quality_report["dataModeDisclosure"],
        }
        evidence: dict[str, Any] = {
            "taskId": task_id,
            "applicationType": strategy.applicationType,
            "displayName": strategy.displayName,
            "facilityLabel": strategy.facilityLabel,
            "region": region_meta,
            "parameters": state.get("parameters", {}),
            "parameterCatalog": strategy.parameter_schema(),
            "dataMode": data_mode_payload,
            "metrics": metrics_payload,
            "environment": environment,
            "quality": quality_report,
            "datasets": datasets_meta,
            "algorithms": algorithms,
            "limitations": limitations,
            "selectedCandidateIds": ws.candidate_payload["selectedCandidateIds"],
            "suggestedFacilityCount": int(ws.candidate_payload.get("suggestedFacilityCount", 0) or 0),
            "suggestedFacilityCountSource": ws.candidate_payload.get("suggestedFacilityCountSource"),
            "suggestedFacilityCountRationale": ws.candidate_payload.get("suggestedFacilityCountRationale"),
            "candidateCount": int(ws.candidate_payload.get("candidateCount", 0) or 0),
            "selectedFacilityCount": int(ws.candidate_payload.get("selectedFacilityCount", 0) or 0),
            "candidateAudit": ws.candidate_payload.get("candidateAudit") or {},
            "topCandidates": top_candidates,
            "scoring": ws.candidate_payload["scoring"],
            "coverageOnly": coverage_only,
            "coverageMetrics": coverage_metrics,
        }
        ws.evidence = evidence
        self.store.update_task(task_id, lambda t: setattr(t, "warnings", list(warnings)))
        return {
            "evidence": evidence,
            "quality_report": quality_report,
            "limitations": limitations,
            "warnings": warnings,
        }
