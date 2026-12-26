# CityDomain Brain V3.1 — 第三阶段 GIS 深层治理与算法质量保障报告

日期：2026-12-26  
代码基线：`HEAD = 1860eb4`，前两轮改动未提交，本轮继续在其工作区上实施，未执行 reset/checkout/clean/commit。

## 1. 审计发现

### 1.1 审计范围

- `spatial/accessibility/walking_builder.py`
- `spatial/accessibility/walking_impedance.py`
- `spatial/accessibility/walking_access.py`
- `spatial/accessibility/walking_model.py` / `walking_geometry.py` / `walking_evaluation.py`
- `spatial/optimization/mclp.py` / `road_multiobjective.py` / `p_median_p_center.py`
- `agent/graph/optimization_nodes.py` / `optimization_selection.py` / `optimization_scenarios.py`
- 调用链：`candidate_nodes → network_nodes → optimization_nodes → spatial.optimization.*`
- 结果证据：`layer_builder`、`report_builder`、`report_export`、任务结果 payload

审计结论：架构分层、Domain 隔离、无循环依赖仍然成立；本轮发现的主要问题集中在**路网元数据不变量、异常输入、未吸附候选点与求解结果校验**，而不是算法公式本身。

### 1.2 P0/P1/P2 问题清单

#### P1-G1：缺失图边被当作阻抗 0

- 位置：`walking_access._edge_impedance`、`_partial_edge_cost`、`_dijkstra_from_snap`、`_distance_between`
- 证据：旧实现 `if graph.has_edge: return weight` 后 `return 0.0`；`line_length<=0` 时返回 `max(0, along)`。这会把“图边不存在/长度无效”伪装成 0 阻抗，可能生成伪可达路径。
- 影响：路网对象与 `edge_lines/edge_nodes` 不同步时，候选/需求距离可能偏小甚至为 0；会污染覆盖率与推荐结果。
- 修复：
  - `_edge_impedance` 返回 `float | None`；缺失边、非有限权重、负权重均返回 `None`；
  - `_partial_edge_cost` 无效返回 `None`；
  - `_dijkstra_from_snap` 遇到无效初始成本返回空可达集；
  - `_distance_between` 不再把 `None` 成本当 0；
  - `snap_points_to_network` 对 `EDGE_NOT_IN_GRAPH` 明确返回无效吸附；
  - 新增测试 `test_snapping_to_a_candidate_edge_missing_from_graph_is_explicitly_invalid_not_zero`。

#### P1-G2：阈值与最大吸附距离未验证

- 位置：`walking_access.snap_points_to_network` / `compute_walking_accessibility`
- 证据：`threshold_meters<=0`、`max_snap_meters` 为 `NaN/inf/<=0` 时会进入距离开方/比较逻辑；NaN 比较可能使所有点异常。
- 修复：统一抛出明确的 `ValueError("... must be a finite positive value in meters")`，不再用默认值掩盖错误。
- 测试：4 组非法阈值/吸附距离参数化测试。

#### P1-G3：未吸附候选点没有求解硬约束

- 位置：`compute_walking_accessibility` → `solve_road_multiobjective` → 独立 p-Median/p-Center。
- 证据：旧 `candidate_distances` 中 `None` 表示不可达，但求解器候选变量 `y[j]` 没有“未吸附候选必须为 0”的约束；在目标空间或有额外预算时，可能出现被选中但无覆盖贡献的候选点。
- 修复：
  - `compute_walking_accessibility` 输出 `eligibleCandidates`（`cSnaps.valid`）；
  - `solve_road_multiobjective` 新增可选 `eligible_candidates`：不可用候选 `y[j] == 0`；
  - 求解后 `validate_solver_solution` 再次拒绝选中未吸附候选；
  - 独立 p-Median/p-Center 对 `candidateDistancesMeters` 过滤不可吸附列并映射回原始索引；
  - 不改变有效候选的正常求解语义。

#### P1-G4：求解器输出缺少统一校验

- 位置：`optimization_nodes.solve_primary`，现新增 `spatial/optimization/solver_validation.py`。
- 证据：之前直接信任 `McplpSolution.selected_indices`、`objective_weight`、`status`；异常索引或超预算结果可以进入 `apply_primary_selection`，未知索引只是被静默忽略。
- 修复：
  - 独立 `solver_validation.validate_solver_solution(...)` 校验：状态、目标值有限非负、候选索引类型/范围/重复、选中数不超过预算、非解状态不得带选中候选、候选可用性掩码；
  - 主解与 What-if 解都经 `solve_primary` 校验；
  - 校验失败抛 `AppError("OPTIMIZATION_FAILED", ...)`，不伪造正常结果，不进入报告；
  - 未新增空泛的 Solver 接口；OR-Tools 仍只存在于 `spatial.optimization.*`，避免过度抽象。
- 测试：`test_unsnapped_candidate_is_ineligible_for_primary_solver_and_result_validator`。

#### P1-G5：重复端点边只更新图权重，不更新并列几何/长度

- 位置：`walking_builder.build_walking_network` 的重复端点边分支。
- 证据：旧代码在 `graph[...].update(attrs)` 时更换为较低阻抗边，但 `edge_lines`、`edge_lengths` 仍保留旧边；后续过街/坡度/路况匹配和 slope 图层会看到错位数据。
- 修复：维护 `edge_index_by_key`；替换时同步更新 `edge_lines[index]`、`edge_lengths[index]`；统计 `duplicateEndpointEdgeCount`。
- 测试：`test_duplicate_endpoint_edge_uses_lower_impedance_and_keeps_geometry_length_in_sync`。

#### P2-G1：异常/越界坐标被静默跳过

- 位置：`walking_builder` 坐标读取循环。
- 修复：只接受有限且在 WGS84 合法范围内的经度/纬度；统计 `invalidCoordinatePointCount`、写 warning、质量状态降为 `DEGRADED`。
- 测试：`test_invalid_coordinate_points_are_counted_and_degrade_network_quality`。

#### P2-G2：阻抗经验参数与单位审计

- 审计结果：坡度系数、台阶/路面因子、过街等待、交通状态因子均集中在 `walking_model.py` 并保留原注释；没有重复计算或混用“分钟/米”的单位；`walk_speed_mps` 只用于分钟折算。
- 结论：本轮**不改变任何阻抗数值或公式**；经验默认值（如 `up/down=5%`、`steep=15%`、信号灯等待 20s）继续作为已文档化经验假设披露。若未来允许用户配置，应做新版本参数治理，不在本轮擅自改。

#### P2-G3：过街/路况逐边异常仍按条跳过

- 位置：`walking_impedance._apply_crossing_waits`、`_apply_traffic_factors` 的逐边 `except`。
- 现状：单个坏边不会阻断网络，但错误没有逐条统计到质量字段。
- 建议：下一轮在现有 warning/quality 中增加 `crossingMatchFailedCount`、`trafficMatchFailedCount`；本轮不改，避免引入未验证的统计语义。

#### P2-G4：GIS 结果仍以 dict 承载，类型边界部分松散

- 已有 `WalkNetwork`、`SnapResult`、`McplpSolution` 等 dataclass；矩阵和报告 payload 仍是版本兼容的 dict。
- 本轮只增加 `eligibleCandidates` 且保持向后兼容；未强行引入全量 Pydantic 转换层，避免无意义复制和 API 兼容风险。
- 建议：优先把 `WalkingMatrix` 核心不变量抽成只读 dataclass，其他 payload 保持 dict。

#### P2-G5：证据链审计

已核对：

- `walkingAccessibility` 保留 `available/status/method/version/thresholdMeters/maxSnapMeters/baseline.../warnings`；
- Mock 数据明确带 `MOCK` 警告，REAL 失败不会被替代为 Mock；
- 欧氏覆盖与步行覆盖使用不同字段和说明，不混称；
- 优化结果继续带求解状态、算法名、版本、约束、耗时、gap；
- `solver_validation` 失败会显式使任务进入 `OPTIMIZATION_FAILED`，不会进入报告。

未发现新的证据链字段缺失；结果解释仍由后端确定性证据生成，不由 LLM 计算或编造。

## 2. 问题优先级汇总

| 优先级 | 项目 | 状态 |
|---|---|---|
| P1 | 缺失图边零阻抗 / 无效部分边成本 | 已修复并测试 |
| P1 | 阈值/最大吸附距离异常输入 | 已修复并测试 |
| P1 | 未吸附候选加入求解 | 已约束并校验 |
| P1 | 求解器输出结果未校验 | 已新增结果契约校验 |
| P1 | 重复端点边几何/长度错位 | 已修复并测试 |
| P2 | 越界/非有限坐标静默丢弃 | 已计数并降级披露 |
| P2 | 过街/路况异常统计缺失 | 保留为后续 |
| P2 | 矩阵/DTO 松散 dict | 保留兼容，后续渐进类型化 |

## 3. 重构方案（本轮实际执行）

1. **先只读审计**：检查 `git status`、相关模块与调用链；确认前两轮工作区改动保留。
2. **Walking Access 正确性修复**：只改异常边/异常参数的行为，不改正常路网 Dijkstra 和阻抗数值。
3. **Walking Builder 数据完整性修复**：重复边同步元数据、非法坐标显式统计。
4. **Solver 结果契约**：新增最小完整校验模块；没有为了“有接口”而重写 OR-Tools 适配器。
5. **边界测试**：新增独立治理测试文件，随后跑 walking、solver、任务、全量回归。

## 4. 实际修改文件

### 新增

- `backend/app/spatial/optimization/solver_validation.py`
- `backend/tests/spatial/test_walking_governance.py`

### 修改

- `backend/app/spatial/accessibility/walking_access.py`
- `backend/app/spatial/accessibility/walking_builder.py`
- `backend/app/spatial/optimization/road_multiobjective.py`
- `backend/app/agent/graph/optimization_nodes.py`
- `backend/app/agent/graph/optimization_selection.py`
- `backend/app/spatial/optimization/solver_validation.py`（新增文件）
- `docs/gis-deep-governance-round3-2026-12-26.md`

### 未改动/保留

- 第一轮、第二轮全部未提交工作区改动保留。
- 没有修改 GIS 坐标转换公式、阻抗权重、路网阻断/桥梁/虚拟桥接语义、求解器目标函数。
- 没有修改任何前端文件或 HTTP API 路径。

## 5. 新增模块及职责

| 模块 | 职责 |
|---|---|
| `solver_validation.py` | 纯结果契约校验：索引、预算、状态、目标值、候选可用性；不依赖 OR-Tools/Domain 框架 |
| `test_walking_governance.py` | 路网元数据、吸附异常、非法参数、未吸附候选与求解器契约边界测试 |

## 6. 模块依赖关系

```text
Domain (facility_count / optimization_recommendation)   ← 无 OR-Tools / FastAPI
        ↑
Agent graph (optimization_nodes)
  ├─ optimization_payloads / scenarios / selection / euclidean
  ├─ solver_validation（只依赖标准库）
  └─ spatial.optimization.* (OR-Tools 仅在此层)

spatial.accessibility
  walking.py facade
    ├─ walking_model.py
    ├─ walking_impedance.py → walking_model
    ├─ walking_geometry.py  → walking_model
    ├─ walking_builder.py   → model + impedance + geometry
    ├─ walking_access.py    → model + builder 数据类型
    └─ walking_evaluation.py→ model
```

静态检查：

```text
Domain 对外层违规依赖：0
Application → Infrastructure / Providers / API：0
模块级循环依赖：0
OR-Tools import 仅存在于：
  spatial.optimization.mclp
  spatial.optimization.p_median_p_center
  spatial.optimization.road_multiobjective
```

## 7. 算法正确性验证

- 正常阻抗模型未变：walking 26 项既有测试全部通过；
- 第三阶段新增 8 项治理边界测试全部通过；
- 原有完整回归：`pytest tests` **719 passed, 1 skipped**；
- `walking.py` 第一、二轮拆分符号保持完整；与原始 HEAD 相比，**42 个符号 AST 仍一致**；有 7 个函数因本轮缺陷修复被有意修改：
  - `build_walking_network`
  - `snap_points_to_network`
  - `_edge_impedance`
  - `_partial_edge_cost`
  - `_dijkstra_from_snap`
  - `_distance_between`
  - `compute_walking_accessibility`
- 本轮修复没有改变有效路网的正常权重计算；变化仅在异常边/异常输入/候选不合法时由“静默错误结果”变成显式不可用/失败；
- 不能仅凭测试通过宣称所有 GIS 结果绝对正确；真实外部数据冒烟仍需执行。

## 8. 新增测试

`backend/tests/spatial/test_walking_governance.py`（8 项通过）：

1. 重复端点边替换后图权重、`edge_lines`、`edge_lengths` 一致；
2. 越界坐标被统计、warning 且网络质量 DEGRADED；
3. 候选边不在图中时吸附返回 `EDGE_NOT_IN_GRAPH`，`_edge_impedance` 返回 None，基线不可达而非 0；
4-7. 零/NaN/inf/非正阈值与最大吸附距离显式 `ValueError`；
8. 未吸附候选不能进入主 solver 选中集，且 solver 结果校验器拒绝非法索引/未吸附候选。

## 9. 全量测试结果

```text
后端 Ruff：All checks passed
后端完整 pytest：719 passed, 1 skipped
前端：本轮无代码变更；前两轮验证保持：
  typecheck 通过
  ESLint 通过
  Vitest 34 项通过 + Node 测试通过
  build 通过
  确定性交互 E2E 59/59
架构静态检查：违规 0，循环依赖 0
```

## 10. 尚未解决的问题

1. 过街/路况异常逐边失败统计尚未补全（`P2-G3`）；
2. 矩阵/结果 payload 仍部分依赖 dict；未做全量类型化，避免破坏兼容；
3. `walking_impedance` 经验参数保留原值，不能视为经过实测校准的交通/坡度模型；
4. p-Median/p-Center 的候选过滤已处理不可吸附列，但其完整独立结果校验仍可继续加强；
5. 真实 OSM/高德/DEM/实时路况网络可能需要真实环境冒烟；自动化仅覆盖确定性图形/测试替身；
6. 前两轮和本轮改动都尚未提交 Git。

## 11. 下一阶段建议

1. 为 `WalkingMatrix` 引入只读 TypedDict/dataclass，并保持 JSON 兼容序列化；
2. 增加过街/路况逐边失败统计与结果质量状态；
3. 为 p-Median/p-Center 复用 `validate_solver_solution`，并增加异常指标值测试；
4. 建立固定合成路网的 golden 数值快照测试，防止后续改动改变正常算法结果；
5. 在真实环境完成一次路网构建/优化/报告导出冒烟；
6. 由负责人 review 后统一提交前两轮与第三轮工作区改动。
