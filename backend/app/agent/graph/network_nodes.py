"""路网可达性与步行网络分析节点（从 WorkflowNodes 按职责拆出）。"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from app.application.workspace import TaskWorkspace
from app.core.exceptions import AppError
from app.spatial.accessibility.network import analyze_network_accessibility, build_network_covering_matrix
from app.spatial.accessibility.walking import (
    DEFAULT_DEM_MAX_SAMPLE_POINTS,
    DEFAULT_DEM_MIN_EDGE_LENGTH_METERS,
    DEFAULT_GAP_BRIDGE_MAX_METERS,
    DEFAULT_MAX_SNAP_METERS,
    DEFAULT_TRAFFIC_MATCH_BUFFER_METERS,
    WALKING_NETWORK_METHOD,
    WALKING_NETWORK_VERSION,
    build_walking_network,
    compute_walking_accessibility,
)
from app.spatial.optimization.mclp import (
    McplpSolution,
)

logger = logging.getLogger(__name__)





class NetworkNodesMixin:
    def _compute_network_access(
        self,
        task_id: str,
        ws: TaskWorkspace,
        *,
        threshold: float,
        epsg: int,
        existing_xy: np.ndarray,
        candidate_xy: np.ndarray | None = None,
        selected_indices: list[int] | None = None,
        data_mode: str = "REAL",
    ) -> dict[str, Any]:
        """阶段 22：基于真实 OSM 道路几何的网络最短路径可达性（辅助指标，不替换欧氏主解）。"""
        demand_grid = ws.demand_grid
        roads = ws.datasets.get("roads")
        if demand_grid is None or roads is None:
            ws.network_access = {"available": False, "status": "NO_ROAD_OR_DEMAND", "warnings": ["缺少道路或需求网格，未计算网络可达性"]}
            return ws.network_access
        try:
            points = demand_grid.points
            ws.network_access = analyze_network_accessibility(
                roads_geojson=roads.geojson,
                epsg=epsg,
                demand_xy=np.asarray([(p.x, p.y) for p in points], dtype=float) if points else np.empty((0, 2), dtype=float),
                demand_weights=np.asarray([p.weight for p in points], dtype=float) if points else np.empty(0, dtype=float),
                facility_xy=existing_xy,
                candidate_xy=candidate_xy if candidate_xy is not None else np.empty((0, 2), dtype=float),
                selected_indices=selected_indices or [],
                threshold_meters=float(threshold),
                data_mode=data_mode,
            )
        except Exception as exc:  # noqa: BLE001 - 辅助指标失败不阻断主流程，必须披露
            logger.warning("网络可达性分析失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
            ws.network_access = {
                "available": False,
                "status": "NETWORK_ACCESS_FAILED",
                "warnings": [f"网络可达性分析失败（{type(exc).__name__}），主流程仍使用欧氏覆盖口径"],
            }
        return ws.network_access

    def _build_ws_walking_network(self, ws: TaskWorkspace, epsg: int, data_mode: str) -> Any | None:
        """Build and cache the pedestrian network for REAL tasks; MOCK never masquerades as a real walk network."""
        if data_mode != "REAL":
            ws.walking_network = None
            ws.walking_access = {
                "available": False,
                "status": "NOT_APPLICABLE_MOCK",
                "method": WALKING_NETWORK_METHOD,
                "version": WALKING_NETWORK_VERSION,
                "warnings": ["MOCK 模式的模拟道路不用于真实步行可达性评价；主优化显式降级为欧氏距离模式"],
            }
            return None
        if ws.walking_network is not None:
            return ws.walking_network
        roads = ws.datasets.get("roads")
        if roads is None or roads.feature_count == 0 or roads.geojson is None:
            ws.walking_network = None
            ws.walking_access = {
                "available": False,
                "status": "NO_WALKING_NETWORK",
                "method": WALKING_NETWORK_METHOD,
                "version": WALKING_NETWORK_VERSION,
                "warnings": ["没有可用 OSM 道路几何，无法构建步行网络；主优化显式降级为欧氏距离模式，未伪装步行时间"],
            }
            return None
        water = ws.datasets.get("waterways")
        bridges = ws.datasets.get("bridges")
        barriers = ws.datasets.get("walking_barriers")
        crossings = ws.datasets.get("walking_crossings")
        dem_sampler = self._walking_elevation_sampler(ws.task_id)
        traffic_snapshot = self._walking_traffic_snapshot(ws)
        try:
            network = build_walking_network(
                roads.geojson,
                epsg,
                water_geojson=water.geojson if water is not None else None,
                bridges_geojson=bridges.geojson if bridges is not None else None,
                barriers_geojson=barriers.geojson if barriers is not None else None,
                crossings_geojson=crossings.geojson if crossings is not None else None,
                wheelchair_accessible=bool(getattr(self.settings, "walking_wheelchair_accessible", False)),
                gap_bridge_max_meters=float(getattr(self.settings, "walking_gap_bridge_max_meters", DEFAULT_GAP_BRIDGE_MAX_METERS)),
                elevation_sampler=dem_sampler,
                dem_min_edge_length_meters=float(
                    getattr(self.settings, "walking_dem_min_edge_length_meters", DEFAULT_DEM_MIN_EDGE_LENGTH_METERS)
                ),
                dem_max_sample_points=int(getattr(self.settings, "walking_dem_max_sample_points", DEFAULT_DEM_MAX_SAMPLE_POINTS)),
                traffic_snapshot=traffic_snapshot,
                traffic_match_buffer_meters=float(
                    getattr(self.settings, "walking_realtime_traffic_match_buffer_meters", DEFAULT_TRAFFIC_MATCH_BUFFER_METERS)
                ),
            )
            ws.walking_network = network
            return network
        except Exception as exc:  # noqa: BLE001 - quality failure must be disclosed, not hidden
            logger.warning("步行网络构建失败 task=%s: %s: %s", ws.task_id, type(exc).__name__, exc)
            ws.walking_network = None
            ws.walking_access = {
                "available": False,
                "status": "WALKING_NETWORK_BUILD_FAILED",
                "method": WALKING_NETWORK_METHOD,
                "version": WALKING_NETWORK_VERSION,
                "warnings": [f"步行网络构建失败（{type(exc).__name__}）；主优化显式降级为欧氏距离模式"],
            }
            return None

    def _walking_elevation_sampler(self, task_id: str) -> Any | None:
        """从 Application 用例层取 DEM 采样函数；未启用/初始化失败返回 None（按标签/平地处理并披露）。"""
        if not bool(getattr(self.settings, "walking_dem_enabled", False)):
            return None
        try:
            return self.map_data.walking_elevation_sampler()
        except Exception as exc:  # noqa: BLE001 - DEM 初始化失败不阻断建图
            logger.warning("DEM 高程采样初始化失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
            return None

    def _walking_traffic_snapshot(self, ws: TaskWorkspace) -> dict[str, Any] | None:
        """按配置获取实时路况快照；关闭时返回 None，失败返回不可用快照（由建图结果显式披露）。"""
        if not bool(getattr(self.settings, "walking_realtime_traffic_enabled", False)):
            return None
        region = getattr(ws, "region", None)
        bbox = getattr(region, "bbox", None) if region is not None else None
        if bbox is None or len(bbox) != 4:
            return {
                "provider": "AMAP",
                "dataMode": "REALTIME_TRAFFIC",
                "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
                "available": False,
                "status": "UNAVAILABLE",
                "roadCount": 0,
                "segmentCount": 0,
                "roads": [],
                "warnings": ["缺少区域 bbox，未获取实时路况"],
            }
        try:
            return self.map_data.fetch_realtime_traffic(tuple(float(v) for v in bbox))
        except Exception as exc:  # noqa: BLE001 - 实时路况失败只披露不阻断
            logger.warning("实时路况获取异常 task=%s: %s: %s", ws.task_id, type(exc).__name__, exc)
            return {
                "provider": "AMAP",
                "dataMode": "REALTIME_TRAFFIC",
                "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
                "available": False,
                "status": "UNAVAILABLE",
                "roadCount": 0,
                "segmentCount": 0,
                "roads": [],
                "warnings": [f"实时路况获取异常（{type(exc).__name__}: {exc}）"],
            }

    def _compute_ws_walking_accessibility(
        self,
        ws: TaskWorkspace,
        *,
        threshold: float,
        epsg: int,
        existing_xy: np.ndarray,
        candidate_xy: np.ndarray,
        data_mode: str,
        max_snap_meters: float = DEFAULT_MAX_SNAP_METERS,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        network = ws.walking_network
        if data_mode != "REAL" or network is None or not network.available:
            access = {
                "available": False,
                "status": "NO_WALKING_NETWORK" if data_mode == "REAL" else "NOT_APPLICABLE_MOCK",
                "method": WALKING_NETWORK_METHOD,
                "version": WALKING_NETWORK_VERSION,
                "analysisMode": "WALKING_NETWORK" if data_mode == "REAL" else "NOT_APPLICABLE_MOCK",
                "warnings": ["缺少可用真实步行网络，主优化显式降级为 EUCLIDEAN_FALLBACK；未估算或伪装步行时间"],
            }
            return access, None
        points = ws.demand_grid.points if ws.demand_grid is not None else []
        demand_xy = np.asarray([(p.x, p.y) for p in points], dtype=float) if points else np.empty((0, 2), dtype=float)
        weights = np.asarray([p.weight for p in points], dtype=float) if points else np.empty(0, dtype=float)
        try:
            access, matrix = compute_walking_accessibility(
                network,
                demand_xy=demand_xy,
                demand_weights=weights,
                facility_xy=existing_xy,
                candidate_xy=candidate_xy,
                threshold_meters=threshold,
                max_snap_meters=max_snap_meters,
                data_mode=data_mode,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("步行可达性计算失败 task=%s: %s: %s", ws.task_id, type(exc).__name__, exc)
            access = {
                "available": False,
                "status": "WALKING_ACCESSIBILITY_FAILED",
                "method": WALKING_NETWORK_METHOD,
                "version": WALKING_NETWORK_VERSION,
                "warnings": [f"步行可达性计算失败（{type(exc).__name__}）；主优化显式降级为 EUCLIDEAN_FALLBACK"],
            }
            return access, None
        if not access.get("available"):
            return access, None
        return access, matrix

    def _solve_network_mclp(
        self,
        task_id: str,
        ws: TaskWorkspace,
        *,
        threshold: float,
        epsg: int,
        existing_xy: np.ndarray,
        candidate_result: Any,
        primary_solution: McplpSolution,
        k: int,
        time_limit: float,
        data_mode: str,
    ) -> None:
        """阶段 22：网络最短路径口径的增量 MCLP 辅助模型（与欧氏主解并列披露，不替换主解）。"""
        network_access = ws.network_access or {"available": False, "status": "NOT_AVAILABLE"}
        if not network_access.get("available"):
            network_access["optimization"] = {"available": False, "status": "SKIPPED_NO_NETWORK_ACCESS", "message": "无可用道路网络可达性，未运行网络 MCLP"}
            ws.network_access = network_access
            return
        cands = sorted(candidate_result.candidates, key=lambda c: c.index)
        if not cands:
            network_access["optimization"] = {"available": False, "status": "SKIPPED_NO_CANDIDATES", "message": "没有候选点，未运行网络 MCLP"}
            ws.network_access = network_access
            return
        pool_limit = 40
        pool = sorted(
            sorted(range(len(cands)), key=lambda i: (-cands[i].score, cands[i].index))[:pool_limit]
        )
        if primary_solution.has_solution:
            pool = sorted({*pool, *[int(i) for i in primary_solution.selected_indices if 0 <= int(i) < len(cands)]})
        candidate_xy = np.asarray([(c.x, c.y) for c in cands], dtype=float)
        matrix = build_network_covering_matrix(
            roads_geojson=ws.datasets["roads"].geojson,
            epsg=epsg,
            demand_xy=np.asarray([(p.x, p.y) for p in ws.demand_grid.points], dtype=float),
            facility_xy=existing_xy,
            candidate_xy=candidate_xy,
            candidate_indices=pool,
            threshold_meters=float(threshold),
        )
        if not matrix.get("available") or not matrix.get("poolIndices"):
            network_access["optimization"] = {
                "available": False,
                "status": "SKIPPED_NO_NETWORK_MATCH",
                "message": "道路网络节点吸附失败或候选池为空，未运行网络 MCLP",
                "warnings": matrix.get("warnings") or [],
            }
            ws.network_access = network_access
            return
        demand_weights = [float(p.weight) for p in ws.demand_grid.points]
        baseline_mask = matrix.get("baselineMask") or []
        weights = [0.0 if (idx < len(baseline_mask) and baseline_mask[idx]) else w for idx, w in enumerate(demand_weights)]
        try:
            skill_result = self.skills.execute(
                "optimization.solve_mclp",
                {
                    "weights": weights,
                    "covering": matrix["covering"],
                    "k": int(k),
                    "timeLimitSeconds": float(time_limit),
                    "candidateCount": len(pool),
                },
                services=self.application,
                preconditions={},
            )
            self._audit_skill(task_id, "run_optimization_network", skill_result)
            if not skill_result.success or not isinstance(skill_result.output, dict):
                raise AppError("NETWORK_MCLP_FAILED", f"网络 MCLP 求解工具失败：{(skill_result.error or {}).get('message', '未知错误')}", {"skill": "optimization.solve_mclp"}, status_code=422)
            summary = skill_result.output["solution"]
            selected_pool_positions = [int(v) for v in summary.get("selectedIndices", [])]
            selected_cand_indices = [int(pool[i]) for i in selected_pool_positions if 0 <= i < len(pool)]
            selected_ids = [cands[i].candidateId for i in selected_cand_indices]
            total_weight = float(sum(demand_weights))
            baseline_weight = float(sum(w for idx, w in enumerate(demand_weights) if idx < len(baseline_mask) and baseline_mask[idx]))
            covered = {idx for idx, flag in enumerate(baseline_mask) if flag}
            for pos in selected_pool_positions:
                if 0 <= pos < len(matrix["coveredByCandidate"]):
                    covered.update(matrix["coveredByCandidate"][pos])
            after_weight = float(sum(demand_weights[i] for i in covered if i < len(demand_weights)))
            network_access["optimization"] = {
                "available": True,
                "status": str(summary.get("status")),
                "hasSolution": bool(summary.get("hasSolution")),
                "objectiveValue": summary.get("objectiveValue"),
                "selectedCandidateIndices": selected_cand_indices,
                "selectedCandidateIds": selected_ids,
                "selectedCount": len(selected_ids),
                "k": k,
                "gap": summary.get("gap"),
                "solveTimeMs": summary.get("solveTimeMs"),
                "candidatePoolCount": len(pool),
                "candidatePoolLimit": pool_limit,
                "demandSnapRatio": matrix.get("demandSnapRatio"),
                "candidateSnapRatio": matrix.get("candidateSnapRatio"),
                "baselineNetworkCoverageRatio": round(baseline_weight / total_weight, 6) if total_weight > 0 else 0.0,
                "networkCoverageRatio": round(after_weight / total_weight, 6) if total_weight > 0 else 0.0,
                "networkImprovement": round((after_weight - baseline_weight) / total_weight, 6) if total_weight > 0 else 0.0,
                "message": str(summary.get("message") or ""),
                "warnings": matrix.get("warnings") or [],
                "model": "NETWORK_INCREMENTAL_MCLP_CP_SAT",
                "note": "网络 MCLP 以道路最短路径长度≤服务半径判定覆盖；权重为需求代理权重（非人口）；候选池最多前 40 个单点评分候选（含主解），是辅助对照模型，主推荐仍为欧氏主解。",
            }
        except Exception as exc:  # noqa: BLE001 - 辅助模型失败不阻断主流程，显式披露
            logger.warning("网络 MCLP 求解失败 task=%s: %s: %s", task_id, type(exc).__name__, exc)
            network_access["optimization"] = {"available": False, "status": "NETWORK_MCLP_FAILED", "message": f"{type(exc).__name__}: {exc}"}
        ws.network_access = network_access
