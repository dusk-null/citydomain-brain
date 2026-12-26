# 步行阻抗模型 v3.2 与独立 p-Median / p-Center 求解器

> 2026-12-25 · 对应代码：`backend/app/spatial/accessibility/walking.py`、`backend/app/spatial/optimization/p_median_p_center.py`、`backend/app/agent/graph/optimization_nodes.py`、`backend/app/providers/osm/client.py`

本轮把算法口径从"代理估算"推进到可解释的精确模型，关闭上一轮列出的四项差距：没有独立 p-Median/p-Center 求解器、步行图不含坡度/过街等待/无障碍、跨连通分量直接返回 null、实时路况未明确披露。

> 后续升级（同日晚，步行网络 v3.1.0）：坡度已支持 DEM 端点高差采样、实时路况已接入高德交通态势（机动车口径代理并显式披露），详见 [walking-dem-and-realtime-traffic.md](walking-dem-and-realtime-traffic.md)。本文档的 v3.0.0 描述保留作为阶段记录，现行状态以新文档与代码为准。

## 1. 独立 p-Median / p-Center 求解器

文件：`backend/app/spatial/optimization/p_median_p_center.py`，基于 OR-Tools CP-SAT，与 MCLP / 道路多目标完全独立。

| 求解器 | 函数 | 算法名常量 | 目标 |
| --- | --- | --- | --- |
| p-Median | `solve_p_median(...)` | `P_MEDIAN_CP_SAT` | 最小化加权总出行距离 |
| p-Center | `solve_p_center(...)` | `P_CENTER_CP_SAT` | 最小化最远需求点的最大出行距离 |

共同语义：

- 输入：`demand_weights`（需求权重）、`candidate_distances`（候选×需求距离矩阵，`None` 表示不可达）、`k`（设施预算）、可选 `baseline_distances`（既有设施到需求的基线距离）、`time_limit_seconds`。
- 既有设施固定开放；缺失距离绝不当作 0；候选只在严格改善时建立分配变量。
- 三级字典序求解：① 最大化可达需求权重（未覆盖需求单列）→ ② 最小化目标距离（p-Median 加权总距离 / p-Center 最远距离）→ ③ 在 `sum(y) <= k` 内补满设施预算。
- 返回 `McplpSolution`，`extra` 包含 `meanTravelMeters`、`worstTravelMeters`、`weightedTravelMeters`、`servedDemandWeight`、`unservedDemandWeight`、`stagesCompleted`、`note`。
- 状态：`OPTIMAL` / `FEASIBLE` / `INFEASIBLE` / `TIMEOUT` / `NO_IMPROVEMENT` / `NO_REACHABLE_CANDIDATE` / `NO_DEMAND` / `NO_CANDIDATES` / `INVALID_INPUT`。

接入点：`optimization_nodes.py::_run_standalone_walking_solvers(matrix, k, time_limit_seconds)`。在步行可达性为主路径的优化结果中附加 `walking_access["standaloneSolvers"]`，携带 `note`、`timeLimitSeconds`、`pMedian`、`pCenter`、`selectedCandidateIds` 与 `sameAsPrimarySelection`（说明与主选择是否一致及差异原因）。限时由 `STANDALONE_SOLVER_TIME_LIMIT_SECONDS`（默认 2.0 秒）控制。

## 2. 步行网络阻抗模型（v3.0.0）

`WALKING_NETWORK_METHOD = OSM_WALKING_NETWORK_SHORTEST_PATH`，当时版本 `3.0.0`（现行 `3.1.0`）。

```
impedance = geometric_length
          × terrain_factor          # 台阶 2.2；路面 1.1–1.6（cobblestone/sett/gravel/unpaved/grass/sand/mud…）
          × slope_factor            # 1 + 4 × |incline 坡度|；10% → 1.40，无标签按平地 1.0
          + crossing_wait_seconds × walk_speed_mps   # 等待秒折算为等效米（基准 1.25 m/s）
```

- **坡度**：解析 OSM `incline` 标签（百分比或 up/down 估计）；无标签道路按平地处理，质量报告中给出 `inclineTaggedEdgeCount` / `inclineMaxPercent` / `inclineDataStatus`。
- **过街等待**：Overpass 查询新增 `node["highway"="crossing"]`，解析为 `WALKING_CROSSING` 点数据集；按 `crossing` 类型取保守固定等待：`signal` 20s、`marked` 5s、`zebra/continental/island` 4s、`uncontrolled/unmarked/informal` 6s、`unknown` 8s。节点 5m 内吸附到最近步行边，写入 `crossingWaitSeconds` / `crossingCount`。
- **局部边比例**：起终点投影在同一长边上时，阻抗按沿边比例 (`_partial_edge_cost`) 计算，而非整边长度。
- **无障碍模式**：`WALKING_WHEELCHAIR_ACCESSIBLE=true` 时排除 `wheelchair=no/private/impassable` 以及无坡道标注的 `steps`，质量字段 `accessibilityMode = WHEELCHAIR_ACCESSIBLE`、`wheelchairRestrictedEdgeCount`。
- 边属性：`weight`（阻抗）、`lengthMeters`、`walkTimeMinutes`、`highway`、`bridge`、`tunnel`、`steps`、`terrainFactor`、`slopeFactor`、`slopePercent`、`slopeSource`、`surface`、`wheelchair`、`crossingWaitSeconds`、`crossingCount`。

## 3. 跨连通分量：虚拟桥接与显式不可达原因

不再"跨分量直接返回 null"：

1. 建图后按连通分量分组（NetworkX）。
2. 以 Kruskal 方式在分量间寻找最小节点间隙（`cKDTree` 查询），间隙 ≤ `WALKING_GAP_BRIDGE_MAX_METERS`（默认 80 m）时补一条虚拟边，标记 `virtualGapBridge=True`，质量等级降为 `DEGRADED` 并给出警告。
3. 超过阈值不桥接。不可达需求逐条记录 `unreachableReason`（如 `CROSS_COMPONENT_UNREACHABLE`、`UNREACHABLE_AFTER_COMPONENT_BRIDGE`、`NO_SNAP_WITHIN_MAX_METERS`），汇总到 `unreachableDemandByReason`、`remainingDisconnectedComponents`、`gapBridgeCount`、`gapBridgeMaxGapMeters`、`gapBridgeTotalMeters`。
4. `evaluate_walking_selection` 对不可达配对给出 `UNREACHABLE_AFTER_COMPONENT_BRIDGE` 状态，而不是静默 null。

## 4. 实时路况的明确边界（已于 v3.1.0 升级）

v3.0.0 阶段阻抗模型不接入实时路况，质量字段输出 `realTimeTrafficModeled: False`。同日晚 v3.1.0 已可选接入高德交通态势（机动车口径代理，非步行人流），并补上 DEM 坡度采样，详见 [walking-dem-and-realtime-traffic.md](walking-dem-and-realtime-traffic.md)。

## 5. 配置项

`backend/app/core/config.py` 与 `backend/.env.example`：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WALKING_GAP_BRIDGE_MAX_METERS` | 80 | 虚拟桥接允许的最大节点间隙（米）；超出不桥接 |
| `WALKING_WHEELCHAIR_ACCESSIBLE` | false | 启用轮椅可达模式（排除台阶与明确不可通行路段） |
| `STANDALONE_SOLVER_TIME_LIMIT_SECONDS` | 2.0 | 独立 p-Median / p-Center 求解限时 |

## 6. 测试与验收

- 新增 `backend/tests/spatial/test_p_median_p_center.py`（7 项）：p-Median 选 `[0]` 目标 340、p-Center 选 `[1]` 目标 40、不可达处理、预算补满、非法输入、步行主路径接入 `standaloneSolvers`。
- 扩展 `backend/tests/spatial/test_walking_multiobjective.py`（+4 项）：过街等待折算与同边比例阻抗、台阶/坡度/路面系数、轮椅模式排除、虚拟桥接修复 vs 超阈值保持不可达。
- 扩展 `backend/tests/spatial/test_spatial_trust.py`（+1 项）：规范化器保留并裁剪 `WALKING_CROSSING` 点与 `WALKING_BARRIER` 线。
- 扩展 `backend/tests/providers/test_osm_amap_real_fallbacks.py`（+1 项）：Overpass 查询包含 `node["highway"="crossing"]` 且结果 bundle 含 crossing 节点。
- 全量回归（v3.0.0 阶段）：后端 pytest `615 passed, 1 skipped`、Ruff 通过；前端 typecheck / ESLint / `npm test` 51 项 / build 通过。v3.1.0 后为 `632 passed, 1 skipped`。

## 7. 仍存在的边界

- 坡度已支持 DEM 采样（v3.1.0），但公共 DEM 为地表高程、分辨率约 90 m，短边与超阈值噪声回退为平地；桥下/隧道可能不准。
- 过街等待是保守固定值，不读取真实信号灯配时或行人相位。
- 实时路况为高德机动车口径代理（v3.1.0），不是步行人流；临时封路、施工、天气仍不在模型内，已在输出中显式声明。
- 虚拟桥接仅用于修复小间隙（默认 ≤ 80 m）的拓扑断裂，不等价于真实可通行路径；桥接后的结果质量标记为 `DEGRADED`。
